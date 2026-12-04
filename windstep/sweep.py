from hashlib import sha256
from itertools import combinations
import json
from .allocator import Allocator
from .errors import Rejected
from .inputs import integer, parameters
from .mapping import live_grains, place
from .zone_table import discard_slots, load_zones, save_zones
from .zones import Phase

MAX_CANDIDATES = 6
QUOTA_CODES = {'open_limit', 'active_limit'}


def window_args(raw, geometry):
    zones = raw['zones']
    if type(zones) is int:
        zones = [zones]
    if type(zones) is not list or not 1 <= len(zones) <= MAX_CANDIDATES:
        raise Rejected('argument', f'候选区须为 1 到 {MAX_CANDIDATES} 个区号的列表', 400)
    candidates = [integer(value, '候选区号', 0, geometry.zones - 1) for value in zones]
    if len(set(candidates)) != len(candidates):
        raise Rejected('argument', '候选区号重复', 400)
    budget = integer(raw['budget'], '搬运预算', 1, 4096)
    target = integer(raw['target'], '净增目标', 1, 4096)
    return candidates, budget, target


class Window:
    """候选区窗口整理规划。同一批内先整理的区回收的尾部可供后续区使用；
    所有候选区在整理之前都不作为搬迁目的，避免把块搬进本窗口还要整理的区。
    净可追加槽与搬运数只取决于整理哪些区，次序仅影响每一步能否落位，
    因此按子集寻优、按深度搜索找可行次序。"""

    def __init__(self, conn, device, raw):
        self.device = device
        self.geometry = device.geometry
        self.candidates, self.budget, self.target = window_args(raw, self.geometry)
        self.zones = load_zones(conn, device)
        self.live = {}
        for index in self.candidates:
            zone = self.zones[index]
            if zone.phase == Phase.EMPTY:
                raise Rejected('zone_phase', f'{index} 区是空区，没有可整理的数据')
            self.live[index] = live_grains(conn, device, zone)
        self.sets = [frozenset(combo) for size in range(1, len(self.candidates) + 1)
                     for combo in combinations(sorted(self.candidates), size)]
        self.moves = {subset: sum(len(self.live[index]) for index in subset) for subset in self.sets}
        self.net = {subset: sum(self.geometry.capacity - self.zones[index].tail(self.geometry)
                                for index in subset) - self.moves[subset] for subset in self.sets}
        self.feasible = {}

    def _tail(self, zones):
        return sum(zone.tail(self.geometry) for zone in zones)

    def _place(self, zones, source, cleaned):
        pending = set(self.candidates) - set(cleaned)
        allocator = Allocator(self.geometry, zones, excluded=[*pending])
        locations = allocator.reserve(len(self.live[source]))
        stepped = allocator.zones
        stepped[source].reset()
        return stepped, locations

    def _order(self, subset):
        """为候选子集搜索一条可行的整理次序，返回 (步骤, 终态)；不可行返回 None。"""
        if subset in self.feasible:
            return self.feasible[subset]

        def descend(zones, remaining, steps):
            if not remaining:
                return steps, zones
            cleaned = subset - remaining
            for index in sorted(remaining):
                try:
                    stepped, locations = self._place(zones, index, cleaned)
                except Rejected:
                    continue
                found = descend(stepped, remaining - {index}, steps + [(index, locations, stepped)])
                if found is not None:
                    return found
            return None

        found = descend(self.zones, subset, [])
        self.feasible[subset] = found
        return found

    def _pick(self, budget, target, ranking):
        ranked = sorted((subset for subset in self.sets
                         if self.moves[subset] <= budget and self.net[subset] >= target), key=ranking)
        for subset in ranked:
            found = self._order(subset)
            if found is not None:
                return subset, *found
        return None

    def _best(self, budget):
        ranked = sorted((subset for subset in self.sets if self.moves[subset] <= budget),
                        key=lambda subset: (-self.net[subset], self.moves[subset], len(subset), sorted(subset)))
        for subset in ranked:
            found = self._order(subset)
            if found is not None:
                return subset, *found
        return frozenset(), [], self.zones

    def _blocked(self, affordable, unlimited):
        unbounded_net = self._tail(unlimited[2]) - self._tail(self.zones)
        if unbounded_net >= self.target:
            return {'code': 'move_budget',
                    'message': f'搬运预算不足：{self.budget} 块内最多净增 {affordable} 槽，目标 {self.target} 槽'}
        codes = set()
        for index in self.candidates:
            if index in unlimited[0]:
                continue
            try:
                self._place(unlimited[2], index, unlimited[0])
            except Rejected as failure:
                codes.add(failure.code)
        if codes & QUOTA_CODES:
            return {'code': 'quota', 'message': '开放或活跃区额度不足：可先关闭或结束其他区再整理'}
        if len(unlimited[0]) == len(self.candidates):
            return {'code': 'space',
                    'message': f'候选区全部整理最多净增 {unbounded_net} 槽，目标 {self.target} 槽'}
        return {'code': 'space', 'message': '可追加尾部不足：剩余候选区的活动块无处搬迁'}

    def plan(self):
        reaching = self._pick(self.budget, self.target,
                              lambda subset: (self.moves[subset], len(subset), sorted(subset)))
        if reaching is None:
            subset, steps, final_zones = self._best(self.budget)
            affordable = self._tail(final_zones) - self._tail(self.zones)
            blocked = self._blocked(affordable, self._best(1 << 30))
        else:
            subset, steps, final_zones = reaching
            blocked = None
        plan = {'revision': self.device.revision, 'zones': self.candidates,
                'budget': self.budget, 'target': self.target, 'eligible': reaching is not None,
                'order': [index for index, _, _ in steps],
                'moved': sum(len(self.live[index]) for index, _, _ in steps),
                'net_tail': self._tail(final_zones) - self._tail(self.zones),
                'steps': [self._step(index, locations) for index, locations, _ in steps]}
        if blocked is not None:
            plan['blocked'] = blocked
        material = json.dumps([self.device.id, plan], sort_keys=True, separators=(',', ':')).encode()
        plan['token'] = sha256(material).hexdigest()
        return plan, steps

    def _step(self, index, locations):
        return {'zone': index, 'generation': self.zones[index].generation, 'live': len(self.live[index]),
                'moves': [{'logical': row['logical'], 'from_slot': row['slot'], 'to': dst.describe(self.geometry)}
                          for row, dst in zip(self.live[index], locations, strict=True)]}


def preview(conn, device, raw):
    parameters(raw, ('zones', 'budget', 'target'))
    return Window(conn, device, raw).plan()[0]


def confirm(conn, device, raw):
    parameters(raw, ('zones', 'budget', 'target', 'token'))
    window = Window(conn, device, raw)
    plan, steps = window.plan()
    if raw['token'] != plan['token']:
        raise Rejected('stale_plan', '整理计划已变化，请重新预览')
    cleaned = []
    for index, locations, stepped in steps:
        for row, location in zip(window.live[index], locations, strict=True):
            place(conn, device, row['logical'], location, row['bytes'])
        discard_slots(conn, device, window.zones[index])
        save_zones(conn, device, stepped)
        cleaned.append({'zone': index, 'generation': window.zones[index].generation + 1})
    result = {'order': plan['order'], 'moved': plan['moved'], 'net_tail': plan['net_tail'], 'cleaned': cleaned}
    return result, bool(steps)

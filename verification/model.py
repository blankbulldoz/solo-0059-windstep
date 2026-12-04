"""独立预期模型：按文档语义重写的第二实现，不复用 windstep 的业务代码。

模型只描述介质应有的状态；验收访问器用真实 HTTP 触发操作并读出物理状态，
再与模型逐项比较。出现分歧时，运行器记录首次偏离处的双方值。

计划（plan）是预览：模型只改动影子副本，成功发布时才替换自身区表。
"""

from dataclasses import dataclass, field

EMPTY, OPEN, CLOSED, FINISHED = 'empty', 'open', 'closed', 'finished'


class Denied(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Geometry:
    zones: int
    span: int
    capacity: int
    block_bytes: int
    logical_blocks: int
    open_limit: int
    active_limit: int

    def address(self, zone, slot):
        return zone * self.span + slot

    def require_range(self, start, count, maximum):
        if type(start) is not int or not 0 <= start < self.logical_blocks:
            raise Denied('argument')
        if type(count) is not int or not 1 <= count <= maximum:
            raise Denied('argument')
        if start + count > self.logical_blocks:
            raise Denied('range')


@dataclass
class ZoneState:
    index: int
    generation: int = 0
    pointer: int = 0
    phase: str = EMPTY

    def tail(self, geometry):
        return 0 if self.phase == FINISHED else geometry.capacity - self.pointer

    @property
    def active(self):
        return self.phase in (OPEN, CLOSED)

    def clone(self):
        return ZoneState(self.index, self.generation, self.pointer, self.phase)


@dataclass
class Model:
    geometry: Geometry
    revision: int = 0
    seq: int = 0
    zones: list = field(default_factory=list)
    grains: list = field(default_factory=list)   # 全代物理块：zone/generation/slot/bytes
    logical: dict = field(default_factory=dict)  # logical -> zone/generation/slot
    journal: list = field(default_factory=list)  # outcome/revision/details，seq 为下标 + 1
    readback: dict = field(default_factory=dict)  # logical -> 期望的十六进制读回

    @classmethod
    def provision(cls, geometry):
        return cls(geometry, zones=[ZoneState(index) for index in range(geometry.zones)])

    # ---- 分配：开放 → 关闭 → 空区，同类按区号，额度按当时计数 ----

    @staticmethod
    def _choose(zones, geometry, excluded, pinned):
        candidates = [zone for zone in zones if zone.index not in excluded
                      and (pinned is None or zone.index == pinned) and zone.tail(geometry)]
        if not candidates:
            raise Denied('no_tail')
        open_count = sum(zone.phase == OPEN for zone in zones)
        active_count = sum(zone.active for zone in zones)
        for phase in (OPEN, CLOSED, EMPTY):
            group = [zone for zone in candidates if zone.phase == phase]
            if not group:
                continue
            if phase != OPEN and open_count >= geometry.open_limit:
                raise Denied('open_limit')
            if phase == EMPTY and active_count >= geometry.active_limit:
                raise Denied('active_limit')
            return group[0]
        raise AssertionError('unreachable phase')

    def _reserve(self, count, excluded, pinned, base):
        working = [zone.clone() for zone in base]
        locations = []
        while len(locations) < count:
            zone = self._choose(working, self.geometry, excluded, pinned)
            slot = zone.pointer
            zone.pointer += 1
            zone.phase = FINISHED if zone.pointer == self.geometry.capacity else OPEN
            locations.append((zone.index, zone.generation, slot))
        return locations, working

    # ---- 操作：先在影子副本上判定，成功后才落到模型 ----

    def append(self, start, blocks, zone=None):
        self.geometry.require_range(start, len(blocks), 48)
        pinned = None
        if zone is not None:
            if type(zone) is not int or not 0 <= zone < self.geometry.zones:
                raise Denied('argument')
            pinned = zone
        locations, working = self._reserve(len(blocks), [], pinned, self.zones)
        for offset, (location, data) in enumerate(zip(locations, blocks, strict=True)):
            logical = start + offset
            self._forget(logical)
            self.grains = [grain for grain in self.grains
                           if not (grain['zone'] == location[0] and grain['generation'] == location[1]
                                   and grain['slot'] == location[2])]
            self.grains.append({'zone': location[0], 'generation': location[1],
                                'slot': location[2], 'first_logical': logical, 'bytes': data})
            self.logical[logical] = {'zone': location[0], 'generation': location[1], 'slot': location[2]}
            self.readback[logical] = data.hex()
        self.zones = working
        return {'blocks': [dict(logical=start + offset, zone=location[0], generation=location[1],
                                slot=location[2], physical=self.geometry.address(location[0], location[2]))
                           for offset, location in enumerate(locations)]}

    def trim(self, start, count):
        self.geometry.require_range(start, count, 256)
        released = sorted(logical for logical in self.logical if start <= logical < start + count)
        for logical in released:
            self._forget(logical)
        return {'released': released}

    def _zone(self, zone):
        if type(zone) is not int or not 0 <= zone < self.geometry.zones:
            raise Denied('argument')
        return self.zones[zone]

    def close(self, zone):
        target = self._zone(zone)
        if target.phase != OPEN:
            raise Denied('zone_phase')
        target.phase = CLOSED
        return {'zone': target.index}

    def finish(self, zone):
        target = self._zone(zone)
        if not target.active:
            raise Denied('zone_phase')
        target.phase = FINISHED
        return {'zone': target.index}

    def reset(self, zone):
        target = self._zone(zone)
        if target.phase == EMPTY:
            raise Denied('zone_phase')
        if any(reference['zone'] == target.index and reference['generation'] == target.generation
               for reference in self.logical.values()):
            raise Denied('live_data')
        self._settle(target)
        return {'zone': target.index, 'generation': target.generation}

    def _settle(self, zone):
        self.grains = [grain for grain in self.grains
                       if not (grain['zone'] == zone.index and grain['generation'] == zone.generation)]
        zone.generation += 1
        zone.pointer = 0
        zone.phase = EMPTY

    def _forget(self, logical):
        self.logical.pop(logical, None)
        self.readback.pop(logical, None)

    # ---- 整理：预览不动模型；发布时移植预览的落址并复位源区 ----

    def _plan(self, zone):
        source = self._zone(zone)
        if source.phase == EMPTY:
            raise Denied('zone_phase')
        live = self._live(source)
        base = {'zone': source.index, 'generation': source.generation,
                'live': len(live), 'stale': source.pointer - len(live)}
        try:
            destinations, working = self._reserve(len(live), [source.index], None, self.zones)
        except Denied as blocked:
            return {**base, 'eligible': False, 'blocked': blocked.code}, live, [], None
        net_tail = self.geometry.capacity - source.tail(self.geometry) - len(live)
        moves = [{'logical': claim['logical'], 'from_slot': claim['slot'],
                  'to': dict(zone=slot[0], generation=slot[1], slot=slot[2],
                             physical=self.geometry.address(slot[0], slot[2]))}
                 for claim, slot in zip(live, destinations, strict=True)]
        return ({**base, 'eligible': True, 'net_tail': net_tail,
                 'moves': [{key: move[key] for key in ('logical', 'from_slot', 'to')}
                           for move in moves]},
                live, moves, working)

    def _live(self, source):
        claims = []
        for logical, reference in self.logical.items():
            if reference['zone'] == source.index and reference['generation'] == source.generation:
                claims.append({'logical': logical, 'slot': reference['slot'],
                               'bytes': self._grain(reference)['bytes']})
        return sorted(claims, key=lambda claim: claim['slot'])

    def _grain(self, reference):
        for grain in self.grains:
            if (grain['zone'] == reference['zone'] and grain['generation'] == reference['generation']
                    and grain['slot'] == reference['slot']):
                return grain
        raise AssertionError('mapping without grain')

    def plan(self, zone):
        return self._plan(zone)[0]

    def clean(self, zone, accept=True):
        preview, live, moves, working = self._plan(zone)
        if not preview['eligible'] or not accept:
            raise Denied('stale_plan')
        for claim, move in zip(live, moves, strict=True):
            destination = move['to']
            self._forget(claim['logical'])
            self.grains.append({'zone': destination['zone'], 'generation': destination['generation'],
                                'slot': destination['slot'], 'first_logical': claim['logical'],
                                'bytes': claim['bytes']})
            self.logical[claim['logical']] = {'zone': destination['zone'],
                                              'generation': destination['generation'],
                                              'slot': destination['slot']}
            self.readback[claim['logical']] = claim['bytes'].hex()
        self.zones = working
        self._settle(self.zones[zone])
        return {'zone': preview['zone'], 'generation': self.zones[zone].generation,
                'moved': len(moves), 'net_tail': preview['net_tail']}

    # ---- 回执：拒绝只加日志，介质修订不动 ----

    def accepted(self, command, details, changed=True):
        self.seq += 1
        if changed:
            self.revision += 1
        self.journal.append({'command': command, 'outcome': 'accepted',
                             'revision': self.revision, 'details': details})

    def refused(self, command, code):
        self.seq += 1
        self.journal.append({'command': command, 'outcome': 'refused',
                             'revision': self.revision, 'details': {'code': code}})

    # ---- 观察 ----

    def layout(self):
        rows = []
        for zone in self.zones:
            live = sum(1 for reference in self.logical.values()
                       if reference['zone'] == zone.index and reference['generation'] == zone.generation)
            tail = zone.tail(self.geometry)
            rows.append({'zone': zone.index, 'phase': zone.phase, 'generation': zone.generation,
                         'pointer': zone.pointer, 'base': self.geometry.address(zone.index, 0),
                         'live': live, 'stale': zone.pointer - live, 'tail': tail,
                         'stranded': self.geometry.capacity - zone.pointer - tail,
                         'gap': self.geometry.span - self.geometry.capacity})
        keys = ('live', 'stale', 'tail', 'stranded', 'gap')
        totals = {key: sum(row[key] for row in rows) for key in keys}
        totals.update(open=sum(zone.phase == OPEN for zone in self.zones),
                      active=sum(zone.active for zone in self.zones))
        return {'revision': self.revision, 'totals': totals, 'zones': rows}

    def read(self, start, count):
        self.geometry.require_range(start, count, 256)
        entries = []
        for logical in range(start, start + count):
            reference = self.logical.get(logical)
            if reference is None:
                entries.append({'logical': logical, 'hex': None, 'location': None})
            else:
                entries.append({'logical': logical, 'hex': self.readback[logical],
                                'location': {'zone': reference['zone'],
                                             'generation': reference['generation'],
                                             'slot': reference['slot'],
                                             'physical': self.geometry.address(reference['zone'], reference['slot'])}})
        return {'revision': self.revision, 'blocks': entries}

    def inspect(self, zone):
        target = self._zone(zone)
        row = self.layout()['zones'][zone]
        cells = []
        for grain in self.grains:
            if grain['zone'] == zone and grain['generation'] == target.generation:
                logical = next((entry for entry, reference in self.logical.items()
                                if reference['zone'] == zone and reference['generation'] == target.generation
                                and reference['slot'] == grain['slot']), None)
                cells.append({'slot': grain['slot'], 'first_logical': grain['first_logical'],
                              'logical': logical, 'bytes': grain['bytes'].hex(),
                              'physical': row['base'] + grain['slot']})
        cells.sort(key=lambda cell: cell['slot'])
        return {'revision': self.revision, 'zone': row, 'blocks': cells}

    def journal_entries(self, after, limit):
        return [{'seq': index + 1, **entry} for index, entry in enumerate(self.journal)
                if index + 1 > after][:limit]

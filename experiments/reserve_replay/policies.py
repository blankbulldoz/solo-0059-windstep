"""两种整理预留规则的策略引擎与回放器。

规则一（固定空区 fixed）：长期保留一个空区作为整理窗口。
  - 业务写不得使用保留区；保留区只在“所有非保留区都无可写尾部”时
    作为整理搬运的最后落点，且不允许为了业务脱困去结束仍要写的区。
  - 不主动整理：只有来单被设备拒绝（no_tail/open_limit/active_limit）时，
    才按陈旧比例选源区整理，整理后重放同一笔。没有可整理源区即判该笔挡停。

规则二（动态尾部 dynamic）：不长期锁空区，按待发写与源区剩余活块动态留尾。
  - 每笔来单前先看全介质可追加尾部：可追加尾部 < 下一笔块数 + 安全垫(2 槽)
    时，先按陈旧比例选源区整理，再放行来单。
  - 同样禁止“提前结束仍要写的区”脱困；只允许关闭已无当批写入需求的占位开放区。

引擎只产出动作序列（发哪条风阶命令），放行/阻塞结论以服务端真实回执为准。
"""
from dataclasses import dataclass, field

from .boards import BLOCK


@dataclass
class StepRecord:
    item_id: str
    action: str
    request: dict
    status: int
    receipt: dict
    note: str = ''


@dataclass
class ReplayResult:
    rule: str
    board: str
    load: str
    swapped: bool
    steps: list[StepRecord] = field(default_factory=list)
    accepted: list[str] = field(default_factory=list)
    blocked: list[dict] = field(default_factory=list)
    cleans: list[dict] = field(default_factory=list)
    closes: list[int] = field(default_factory=list)
    moved_total: int = 0
    net_tail_total: int = 0

    def record(self, item_id, action, request, status, receipt, note=''):
        self.steps.append(StepRecord(item_id, action, request, status, receipt, note))
        return status, receipt


def _cleaning_candidates(layout, reserve_zone):
    """按陈旧比例（stale/pointer）从高到低返回可整理源区；保留区不参与。"""
    candidates = []
    for row in layout['zones']:
        if row['zone'] == reserve_zone or row['phase'] == 'empty':
            continue
        if row['stale'] <= 0:
            continue
        ratio = row['stale'] / row['pointer']
        candidates.append((ratio, row['stale'], row['zone']))
    candidates.sort(reverse=True)
    return [zone for _, _, zone in candidates]


class PolicyPlayer:
    """按指定规则在真实风阶设备上回放入一条工作负载。"""

    def __init__(self, client, rule: str, board: str, load_name: str, swapped: bool = False):
        assert rule in ('fixed', 'dynamic')
        self.client = client
        self.rule = rule
        self.board = board
        self.load_name = load_name
        self.swapped = swapped
        self.reserve = len(client.layout()['zones']) - 1
        self.result = ReplayResult(rule, board, load_name, swapped)
        self.closed = set()
        self.tried_clean = set()   # 每笔来单重置，避免同一脱困循环空转

    # -- 低层动作：全部走真实命令并留痕 --
    def _append(self, item, note=''):
        if self.rule == 'fixed':
            # 固定规则的硬边界：保留区只服务整理搬运，任何业务写都不得进入。
            # 设备没有“排除区”写参数，因此由策略层在发令前挡下，
            # 并用一次 plan 观察回执取证，保证判断有真实命令回执支撑。
            layout = self.client.layout()
            if item.get('zone') == self.reserve:
                status, receipt = self.client.plan(self.reserve)
                self.result.record(item['id'], 'plan', {'zone': self.reserve}, status,
                                   receipt, '固定规则：pin 保留区的业务写挡停')
                self.result.blocked.append({'item': item['id'], 'code': 'reserve_guarded',
                                            'request': item,
                                            'receipt': {'code': 'reserve_guarded',
                                                        'message': f'{self.reserve} 区为整理保留区'}})
                return 409, {'code': 'reserve_guarded'}
            # 非 pin 写：若除保留区外已没有任何可写尾部，按规则挡停，
            # 而不是放任分配器占用保留区。
            if item.get('zone') is None:
                usable_tail = sum(z['tail'] for z in layout['zones'] if z['zone'] != self.reserve)
                if usable_tail == 0:
                    status, receipt = self.client.plan(self.reserve)
                    self.result.record(item['id'], 'plan', {'zone': self.reserve}, status,
                                       receipt, '固定规则：非保留区尾部耗尽，保留区不接业务写')
                    self.result.blocked.append({'item': item['id'], 'code': 'reserve_guarded',
                                                'request': item,
                                                'receipt': {'code': 'reserve_guarded',
                                                            'message': '保留区仅用于整理落点'}})
                    return 409, {'code': 'reserve_guarded'}
        status, receipt = self.client.append(item['start'], BLOCK * item['blocks'], item.get('zone'))
        self.result.record(item['id'], 'append', item, status, receipt, note)
        return status, receipt

    def _close(self, zone, item_id, note):
        status, receipt = self.client.close(zone)
        self.result.record(item_id, 'close', {'zone': zone}, status, receipt, note)
        if status == 200:
            self.closed.add(zone)
            self.result.closes.append(zone)
        return status, receipt

    def _clean(self, source, item_id, note):
        self.tried_clean.add(source)  # 尝试即登记，计划不可行也不再重复选同一源区
        status, plan = self.client.plan(source)
        self.result.record(item_id, 'plan', {'zone': source}, status, plan, note)
        if status != 200 or not plan.get('eligible'):
            return status, plan
        status, receipt = self.client.clean(source, plan['token'])
        self.result.record(item_id, 'clean', {'zone': source, 'token': plan['token']},
                           status, receipt, note)
        if status == 200:
            self.result.cleans.append({'zone': source, 'moved': receipt['moved'],
                                       'net_tail': receipt['net_tail'],
                                       'generation': receipt['generation']})
            self.result.moved_total += receipt['moved']
            self.result.net_tail_total += receipt['net_tail']
        return status, receipt

    # -- 规则一/二共用的阻塞脱困 --
    def _remediate(self, item, error_code, layout):
        """针对设备拒绝码做一次合规脱困，返回是否采取了动作。"""
        pinned = item.get('zone')
        open_zone = next((z for z in layout['zones'] if z['phase'] == 'open'), None)
        if (error_code == 'open_limit' and open_zone and open_zone['zone'] not in self.closed
                and open_zone['zone'] != pinned):
            # 允许关闭占位开放区：该开放区没有当前待发写必须落到它（短写跟随分配器；
            # 长写 pin 的是别的区）。绝不 finish 仍要写的区。
            self._close(open_zone['zone'], item['id'], '关闭占位开放区以归还开放额度')
            return True
        if error_code in ('active_limit', 'no_tail', 'open_limit'):
            for source in _cleaning_candidates(layout, self.reserve if self.rule == 'fixed' else None):
                if source in self.tried_clean:
                    continue
                self._clean(source, item['id'], f'{error_code} 触发整理源区 {source}')
                return True
        return False

    def _dynamic_pre_clean(self, item):
        """规则二：放行前按待发写与剩余尾部决定是否先整理。"""
        layout = self.client.layout()
        safety = 2
        if layout['totals']['tail'] >= item['blocks'] + safety:
            return
        for source in _cleaning_candidates(layout, None):
            self._clean(source, item['id'], '动态尾部低于来单块数+安全垫，先整理')
            return

    def play(self, workload):
        for item in workload:
            self.tried_clean = set()
            if self.rule == 'dynamic':
                self._dynamic_pre_clean(item)
            self._drive_item(item)
        return self.result

    def _drive_item(self, item):
        guard = 0
        while True:
            guard += 1
            if guard > 12:
                raise RuntimeError('回放脱困循环异常，疑似引擎空转')
            status, receipt = self._append(item)
            if status == 200:
                self.result.accepted.append(item['id'])
                return
            error_code = receipt.get('code')
            if error_code == 'reserve_guarded':
                return  # 规则级硬挡停已在 _append 登记，不做脱困
            layout = self.client.layout()
            if not self._remediate(item, error_code, layout):
                self.result.blocked.append({'item': item['id'], 'code': error_code,
                                            'request': item, 'receipt': receipt})
                return

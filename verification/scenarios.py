"""验收场景：分叉历史、整理复位与跨区长期轨迹。

所有判定由 verification.model 独立完成；本模块只编排命令、记录证据。
"""

import json

from .harness import Divergence, Harness
from .model import Geometry

# 3 区、每区可写 3 块、跨度 4（留 1 个几何空档）；活跃额度 2，开放额度 1。
SPLIT_GEOMETRY = Geometry(zones=3, span=4, capacity=3, block_bytes=4,
                          logical_blocks=18, open_limit=1, active_limit=2)

# 5 区，每区可写 4 块，跨度 6；活跃额度 3，开放额度 1。
LONG_GEOMETRY = Geometry(zones=5, span=6, capacity=4, block_bytes=4,
                         logical_blocks=32, open_limit=1, active_limit=3)


def _hex(index):
    return f'{index:08x}'


def _blocks(tag, start, count):
    return ''.join(_hex(tag + start + offset) for offset in range(count))


def _write(h, start, count, tag, zone=None):
    return h.append(start, _blocks(tag, start, count), zone)


# ---- 场景一：读回相同、物理不同的两条历史 ----

def _prefix(h, ending):
    h.provision()
    write = _write(h, 0, 2, 10)
    (h.close if ending == 'closed' else h.finish)(0)
    _write(h, 2, 1, 20, zone=1)
    h.close(1)
    return {'write': write['payload']}


def _split_observe(h):
    return {'read': h.read(0, 4), 'layout': h.layout(),
            'zone0': h.zone(0)['zone'], 'zone1': h.zone(1)['zone'],
            'plan_zone1': h.plan(1)}


def _split_maintenance(h, ending):
    if ending == 'closed':
        h.trim(2, 1)
        h.reset(1)
        h.clean(0, h.plan(0)['token'])
        h.trim(0, 2)
        return {'released_zone1': True, 'reset_zone1': True, 'cleaned_zone0_from': 'closed'}
    h.clean(0, h.plan(0)['token'])
    h.trim(0, 2)
    h.trim(2, 1)
    h.reset(1)
    return {'released_zone1': True, 'reset_zone1': True, 'cleaned_zone0_from': 'finished'}


def _split_final(h):
    layout = h.layout()
    return {'generations': {row['zone']: row['generation'] for row in layout['zones']},
            'zone0_blocks': h.zone(0)['blocks'], 'zone1_blocks': h.zone(1)['blocks'],
            'totals': layout['totals'], 'journal': h.journal_delta()}


def _digest(block):
    return (block['logical'], block['hex'], block['location'])


def _outcome(result):
    if result['outcome'] == 'accepted':
        return {'outcome': 'accepted', 'revision': result['revision'], 'seq': result['seq']}
    return {'outcome': 'refused', 'code': result['code'],
            'revision': result['revision'], 'seq': result['seq']}


def split(report):
    results = {}
    for ending in ('closed', 'finished'):
        h = Harness(SPLIT_GEOMETRY, name=f'分叉-{ending}')
        try:
            state = _prefix(h, ending)
            observations = _split_observe(h)
            h.restart()
            after_restart = _split_observe(h)
            probe = h.append(4, _hex(30), zone=2)
            if ending == 'finished':
                # 结束后的源区仍可观察，但已无尾部；这一笔只追加拒绝日志。
                h.append(6, _hex(31), zone=0)
            maintenance = _split_maintenance(h, ending)
            h.restart()
            final = _split_final(h)
            results[ending] = {
                'state': state, 'observations': observations,
                'after_restart': after_restart, 'probe': probe,
                'maintenance': maintenance, 'final': final, 'trail': h.trail,
                'coverage': {'refusals': dict(h.coverage['refusals']),
                             'refusal_only_journal': list(h.coverage['refusals_journal_only']),
                             'restarts': h.coverage['restarts']}}
        finally:
            h.shutdown()

    closed, finished = results['closed'], results['finished']
    read_closed = [_digest(block) for block in closed['observations']['read']['blocks']]
    read_finished = [_digest(block) for block in finished['observations']['read']['blocks']]
    if read_closed != read_finished:
        raise AssertionError('分叉场景不成立：两条历史读回不同')
    zone0 = {ending: results[ending]['observations']['zone0'] for ending in results}
    totals = {ending: results[ending]['observations']['layout']['totals'] for ending in results}
    probes = {ending: results[ending]['probe'] for ending in results}
    finals = {ending: results[ending]['final'] for ending in results}
    plans = {ending: json.loads(results[ending]['observations']['plan_zone1']['signature'])
             for ending in results}

    if zone0['closed']['phase'] != 'closed' or zone0['closed']['stranded'] != 0:
        raise AssertionError(('关闭收尾的区分类不符', zone0['closed']))
    if zone0['finished']['phase'] != 'finished' or zone0['finished']['stranded'] != 1:
        raise AssertionError(('提前结束的区分类不符', zone0['finished']))
    if totals['closed']['active'] != 2 or totals['finished']['active'] != 1:
        raise AssertionError(('活跃额度未随收尾方式变化', totals))
    if probes['closed']['outcome'] != 'refused' or probes['closed'].get('code') != 'active_limit':
        raise AssertionError(('关闭收尾后空区写不应可接', probes['closed']))
    if probes['finished']['outcome'] != 'accepted':
        raise AssertionError(('提前结束后空区写应可接', probes['finished']))
    move_zone = {ending: plans[ending]['moves'][0]['to']['zone'] for ending in plans}
    if move_zone['closed'] != 0 or move_zone['finished'] != 2:
        raise AssertionError(('整理目的区未体现收尾差异', move_zone))
    if not all(result['after_restart'] == result['observations'] for result in results.values()):
        raise AssertionError('重启后观察与重启前不同')
    generations = {ending: finals[ending]['generations'] for ending in finals}
    if generations['closed'][0] != 1 or generations['closed'][1] != 1:
        raise AssertionError(('整理与复位后的代次不可见', generations['closed']))
    if generations['finished'][0] != 1:
        raise AssertionError(('整理后的代次不可见', generations['finished']))
    if any(finals[ending]['zone0_blocks'] for ending in finals):
        raise AssertionError('整理后源区仍留有物理块')
    if any(finals[ending]['generations'].get(1) != 1 for ending in finals):
        raise AssertionError(('复位后区 1 代次未推进', finals))
    for ending in finals:
        totals_after = finals[ending]['totals']
        if totals_after['live'] + totals_after['stale'] + totals_after['tail'] \
                + totals_after['stranded'] + totals_after['gap'] != 12:
            raise AssertionError(('重启后空间分类不守恒', totals_after))

    report['trail'] = {ending: results[ending]['trail'] for ending in results}
    report['split'] = {
        'readback': read_closed,
        'readback_identical': True,
        'zone0': zone0,
        'totals': totals,
        'probe_empty_zone': {ending: _outcome(probes[ending]) for ending in probes},
        'plan_zone1': plans,
        'generations_after_restart': generations,
        'refusals_journal_only': {ending: results[ending]['coverage']['refusal_only_journal']
                                  for ending in results},
        'restarts': {ending: results[ending]['coverage']['restarts'] for ending in results},
    }
    report['minimal_combinations'] = [
        {'goal': '区分读回相同的关闭/提前结束历史',
         'commands': ['append', 'close 或 finish', 'append', 'layout', 'zone', 'plan'],
         'evidence': 'phase、stranded、active 与整理目的区'},
        {'goal': '判定指向空区的下一笔是否可接',
         'commands': ['layout（取当时 active 与 active_limit）', 'append(zone=空区)'],
         'evidence': '关闭收尾 refused:active_limit；提前结束 accepted'},
        {'goal': '区分被拒命令仅追加日志',
         'commands': ['只读 layout 前后', 'journal?after=游标'],
         'evidence': 'layout 修订与物理块不变，日志新增一条 refused 且修订为旧值'},
        {'goal': '观察整理/复位后的代次与空间分类',
         'commands': ['clean 或 reset', 'restart', 'layout', 'zone'],
         'evidence': 'generation 增加且源区 blocks 清空，分类在重启前后一致'},
    ]
    report['guarantees'].extend([
        {'id': 'read-equal-physical-different',
         'statement': '读回相同不足以判定历史：区状态、封闭尾部与整理目的区仍能区分关闭和提前结束',
         'commands': ['append', 'close|finish', 'append', 'read', 'layout', 'plan'],
         'verified': True},
        {'id': 'empty-zone-write-independent-quota',
         'statement': '指向空区的下一笔按当时活跃额度独立判定：关闭收尾拒绝 active_limit，提前结束接受',
         'commands': ['append(zone=2)'],
         'verified': True},
        {'id': 'refusal-journal-only',
         'statement': '被拒命令只追加一条拒绝日志，修订号不动，布局与物理块不变',
         'commands': ['append(refused)'],
         'verified': True},
        {'id': 'generation-after-clean-reset-restart',
         'statement': '整理与复位后的区代次及空间分类在重启后仍可观察',
         'commands': ['clean', 'reset', 'restart', 'layout', 'zone'],
         'verified': True},
    ])


# ---- 场景二：跨 5 个区的长期轨迹 ----

def long_trajectory(report):
    h = Harness(LONG_GEOMETRY, name='跨区长轨迹')
    events = []
    try:
        h.provision()
        events.append(('fill-zone0', _write(h, 0, 4, 10)))
        events.append(('open-zone1', _write(h, 4, 3, 20, zone=1)))
        events.append(('close-zone1', h.close(1)))
        events.append(('open-zone2', _write(h, 7, 2, 30, zone=2)))
        events.append(('close-zone2', h.close(2)))
        events.append(('open-zone3', _write(h, 9, 1, 40, zone=3)))
        events.append(('close-zone3', h.close(3)))
        events.append(('zone4-refused-active-limit', _write(h, 10, 1, 50, zone=4)))
        events.append(('finish-zone2-frees-slot', h.finish(2)))
        events.append(('walk-closed-then-open', _write(h, 10, 2, 60)))
        events.append(('trim-stale', h.trim(4, 3)))
        events.append(('overwrite-zero', h.append(0, '00000000' + _hex(70))))
        h.restart()
        events.append(('restart-1', {'totals': h.layout()['totals']}))
        stale = h.plan(0)
        events.append(('preview-zone0', stale['signature']))
        events.append(('write-changes-plan', _write(h, 12, 2, 80)))
        events.append(('clean-stale-refused', h.clean(0, stale['token'])))
        events.append(('clean-fresh', h.clean(0, h.plan(0)['token'])))
        events.append(('trim-zone1', h.trim(4, 3)))
        events.append(('trim-logical10', h.trim(10, 1)))
        events.append(('reset-zone1', h.reset(1)))
        events.append(('reset-live-refused', h.reset(2)))
        events.append(('reopen-zone1', _write(h, 11, 2, 90, zone=1)))
        events.append(('close-zone1-again', h.close(1)))
        events.append(('append-closed-zone1', _write(h, 13, 1, 95, zone=1)))
        events.append(('finish-zone1', h.finish(1)))
        events.append(('no-tail-zone3', _write(h, 14, 1, 96, zone=3)))
        events.append(('trim-zone2', h.trim(7, 2)))
        events.append(('reset-zone2', h.reset(2)))
        events.append(('reopen-zone2', _write(h, 14, 3, 97)))
        h.restart()
        events.append(('restart-2', {'totals': h.layout()['totals']}))
        events.append(('append-last', _write(h, 17, 1, 98)))
        snapshot = {'layout': h.layout(), 'read': h.read(0, 32),
                    'zones': {index: h.zone(index) for index in range(LONG_GEOMETRY.zones)},
                    'journal': h.journal_delta()}
        report['trail'] = h.trail
        report['long'] = _long_summary(events, snapshot, h)
    finally:
        h.shutdown()
    report['guarantees'].extend([
        {'id': 'cross-zone-allocation',
         'statement': '跨 5 区选址按开放→关闭→空区与区号排序，额度在每笔写入时独立结算',
         'commands': ['append(unpinned)', 'append(zone=n)', 'close', 'finish'],
         'verified': True},
        {'id': 'stale-plan-after-write',
         'statement': '预览后介质变化使旧整理令牌失效，重新预览后才允许发布',
         'commands': ['plan', 'append', 'clean(stale)', 'clean(fresh)'],
         'verified': True},
        {'id': 'restart-preserves-everything',
         'statement': '两处重启都保持日志、代次、映射与空间分类',
         'commands': ['restart', 'layout', 'zone', 'read', 'journal'],
         'verified': True},
    ])


def _long_summary(events, snapshot, h):
    state = snapshot['layout']
    coverage = h.coverage
    checks = {
        'phases': list(coverage['phases']),
        'generations': {row['zone']: row['generation'] for row in state['zones']},
        'totals': state['totals'],
        'commands': coverage['commands'],
        'refusals': coverage['refusals'],
        'refusal_only_journal': len(coverage['refusals_journal_only']),
        'restarts': coverage['restarts'],
        'trail_steps': len(h.trail),
    }
    for row in state['zones']:
        if row['live'] + row['stale'] != row['pointer']:
            raise AssertionError(('指针分类不守恒', row))
        if row['live'] + row['stale'] + row['tail'] + row['stranded'] != LONG_GEOMETRY.capacity:
            raise AssertionError(('区空间分类不守恒', row))
    if state['totals']['live'] + state['totals']['stale'] + state['totals']['tail'] \
            + state['totals']['stranded'] + state['totals']['gap'] \
            != LONG_GEOMETRY.zones * LONG_GEOMETRY.span:
        raise AssertionError(('设备空间分类不守恒', state['totals']))
    if not all(phase in checks['phases'] for phase in ('empty', 'open', 'closed', 'finished')):
        raise AssertionError(('长轨迹未覆盖全部区态', checks['phases']))
    if coverage['restarts'] < 2:
        raise AssertionError(('长轨迹重启不足', coverage['restarts']))
    if not {'stale_plan', 'live_data', 'active_limit', 'no_tail'} <= set(coverage['refusals']):
        raise AssertionError(('长轨迹缺少关键拒绝', coverage['refusals']))
    if not coverage['refusals_journal_only']:
        raise AssertionError('长轨迹没有出现只追加日志的被拒命令')
    if max(checks['generations'].values()) < 1:
        raise AssertionError(('长轨迹没有可观察的代次推进', checks['generations']))
    return {'events': _event_view(events), 'final': {
                'revision': state['device']['revision'], 'totals': state['totals'],
                'zones': state['zones']},
            'coverage': checks}


def _event_view(events):
    view = []
    for name, value in events:
        if isinstance(value, dict) and 'outcome' in value:
            view.append({'step': name, **_outcome(value)})
        else:
            view.append({'step': name, 'evidence': value})
    return view


def run_scenario(name):
    report = {'scenario': name, 'ok': True, 'guarantees': [], 'divergence': None}
    try:
        if name == 'split':
            split(report)
        elif name == 'long':
            long_trajectory(report)
        else:
            raise ValueError(name)
    except Divergence as divergence:
        report['ok'] = False
        report['trail'] = divergence.trail
        report['divergence'] = {
            'step': divergence.step, 'action': divergence.action, 'label': divergence.label,
            'request': _last_request(divergence.trail),
            'expected': divergence.expected, 'actual': divergence.actual,
        }
        report['next'] = 'python3 -m verification --replay <本报告路径>'
    return report


def _last_request(trail):
    for entry in reversed(trail):
        if entry.get('diverged'):
            return {'method': entry['method'], 'path': entry['path'],
                    'request': entry.get('request'), 'query': entry.get('query')}
    return None

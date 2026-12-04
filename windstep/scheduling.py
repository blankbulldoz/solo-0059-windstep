"""非改盘面的写入窗口排程。

排程只读取当前区状态，在影子区表上模拟追加与关闭，不写介质、不推进修订。
清单中的每笔请求记录块数、关键写或后台写、最迟完成步、依赖和可选指定区。
比较目标先按期完成的关键写笔数，再按期完成的后台块数。
"""

from dataclasses import replace
from hashlib import sha256
import json

from .allocator import Allocator
from .errors import Rejected
from .inputs import integer, parameters
from .zones import Phase


MAX_REQUESTS = 12
MAX_BLOCKS = 48
MAX_DEADLINE = 64
MAX_LIMIT = 500_000
DEFAULT_LIMIT = 12_000
KINDS = {'critical': '关键写', 'background': '后台写'}


def _text(value, name):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 16 or not value.isprintable():
        raise Rejected('argument', f'{name}须为 1 到 16 个可见字符', 400)
    return value.strip()


def _has_cycle(drafts):
    needs = {draft['id']: set(draft['depends']) for draft in drafts}
    ready = sorted(key for key, value in needs.items() if not value)
    visited = 0
    while ready:
        key = ready.pop()
        visited += 1
        for other in sorted(needs):
            if key in needs[other]:
                needs[other].discard(key)
                if not needs[other]:
                    ready.append(other)
    return visited != len(drafts)


def _requests(raw, geometry):
    items = raw.get('requests')
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_REQUESTS:
        raise Rejected('argument', f'待发清单须为 1 到 {MAX_REQUESTS} 笔请求', 400)
    drafts = []
    for entry in items:
        if not isinstance(entry, dict):
            raise Rejected('argument', '每笔请求须为对象', 400)
        parameters(entry, ('id', 'blocks', 'kind', 'deadline'), ('depends', 'zone'))
        entry = {'depends': [], **entry}
        kind = entry['kind']
        if kind not in KINDS:
            raise Rejected('argument', '请求类别须为 critical 或 background', 400)
        depends = entry.get('depends', [])
        if not isinstance(depends, list) or len(depends) > MAX_REQUESTS:
            raise Rejected('argument', '依赖须为请求编号列表', 400)
        drafts.append({
            'id': _text(entry['id'], '请求编号'), 'kind': kind,
            'blocks': integer(entry['blocks'], '块数', 1, MAX_BLOCKS),
            'deadline': integer(entry['deadline'], '最迟完成步', 1, MAX_DEADLINE),
            'depends': sorted(_text(depend, '依赖编号') for depend in depends),
            'zone': integer(entry['zone'], '指定区', 0, geometry.zones - 1) if entry.get('zone') is not None else None,
        })
    known = {draft['id'] for draft in drafts}
    if len(known) != len(drafts):
        raise Rejected('argument', '请求编号重复', 400)
    for draft in drafts:
        if any(depend not in known or depend == draft['id'] for depend in draft['depends']):
            raise Rejected('argument', f'请求 {draft["id"]} 的依赖不存在或自指', 400)
    if _has_cycle(drafts):
        raise Rejected('argument', '依赖关系成环', 400)
    return drafts, max(draft['deadline'] for draft in drafts)


def _limit(raw):
    return integer(raw.get('limit', DEFAULT_LIMIT), '搜索上限', 1, MAX_LIMIT)


def _token(device, drafts, start_step, limit):
    canonical = [{key: draft[key] for key in ('id', 'kind', 'blocks', 'deadline', 'depends', 'zone')}
                 for draft in sorted(drafts, key=lambda item: item['id'])]
    material = json.dumps([device.id, device.revision, canonical, start_step, limit],
                          sort_keys=True, separators=(',', ':')).encode()
    return sha256(material).hexdigest()


def _score(done, drafts):
    by_id = {draft['id']: draft for draft in drafts}
    critical = 0
    blocks = 0
    for request_id, step in done.items():
        draft = by_id[request_id]
        if step <= draft['deadline']:
            if draft['kind'] == 'critical':
                critical += 1
            else:
                blocks += draft['blocks']
    return critical, blocks


def _earliest(done, drafts, first_step):
    """只沿依赖链估算最早完成，忽略介质资源；用作可完成量的上界。"""
    by_id = {draft['id']: draft for draft in drafts}
    memo = {}

    def earliest(request_id):
        if request_id in done:
            return done[request_id]
        if request_id not in memo:
            draft = by_id[request_id]
            memo[request_id] = max([first_step - 1] + [earliest(depend) for depend in draft['depends']]) + 1
        return memo[request_id]

    return {draft['id']: earliest(draft['id']) for draft in drafts}


def _potential(done, drafts, first_step):
    """完成量上界：已完成成绩加剩余请求的依赖链上界。"""
    moments = _earliest(done, drafts, first_step)
    critical, blocks = _score(done, drafts)
    for draft in drafts:
        if draft['id'] in done:
            continue
        if moments[draft['id']] <= draft['deadline']:
            if draft['kind'] == 'critical':
                critical += 1
            else:
                blocks += draft['blocks']
    return critical, blocks


class _Exhausted(Exception):
    pass


def _plan(drafts, zones, geometry, start_step, limit):
    """在影子区表上作有界深度优先搜索，返回截至停止点的最优可回放方案。

    节点穷尽或搜索上限用尽都会正常返回；后者在 search.truncated 中标出，
    并保留停止前的最好方案，值班员可以回放它，也能看到与上界的差距。
    """
    by_id = {draft['id']: draft for draft in drafts}
    last = max(draft['deadline'] for draft in drafts)
    best = {'score': (0, 0), 'steps': (), 'done': {}}
    visited = set()
    budget = {'explored': 0, 'truncated': False}

    def order(steps):
        return len(steps), json.dumps(list(steps), sort_keys=True, separators=(',', ':'))

    def retain(score, steps, done):
        if score < best['score']:
            return
        if score > best['score'] or order(steps) < order(best['steps']):
            best.update(score=score, steps=steps, done=dict(done))

    def ceiling(done, steps):
        """依赖链上界：已完成的成绩加上剩余请求的最好可能。"""
        following = start_step + len(steps) + 1
        if following > last:
            return _score(done, drafts)
        return _potential(done, drafts, following)

    def cannot_improve(done, steps):
        return ceiling(done, steps) <= best['score']

    def signature(zones, done, steps):
        return (tuple((zone.index, zone.generation, zone.pointer, zone.phase) for zone in zones),
                tuple(sorted(done.items())), len(steps))

    def expand(zones, done, steps):
        budget['explored'] += 1
        if budget['explored'] > limit:
            raise _Exhausted
        retain(_score(done, drafts), steps, done)
        if start_step + len(steps) >= last:
            return
        ready = sorted((draft['id'] for draft in drafts
                        if draft['id'] not in done
                        and all(depend in done for depend in draft['depends'])),
                       key=lambda key: (by_id[key]['deadline'], by_id[key]['blocks'], key))
        for request_id in ready:
            draft = by_id[request_id]
            actor = Allocator(geometry, zones, pinned=draft['zone'])
            try:
                locations = actor.reserve(draft['blocks'])
            except Rejected:
                continue
            branch_done = {**done, request_id: start_step + len(steps) + 1}
            branch_steps = steps + ({'turn': 'append', 'request': request_id,
                                     'blocks': draft['blocks'], 'zone': draft['zone'],
                                     'places': [(item.zone, item.slot) for item in locations]},)
            mark = signature(actor.zones, branch_done, branch_steps)
            if mark not in visited:
                visited.add(mark)
                if not cannot_improve(branch_done, branch_steps):
                    expand(actor.zones, branch_done, branch_steps)
        for zone in zones:
            if zone.phase != Phase.OPEN:
                continue
            branch_zones = [replace(item) for item in zones]
            branch_zones[zone.index].close()
            branch_steps = steps + ({'turn': 'close', 'zone': zone.index},)
            mark = signature(branch_zones, done, branch_steps)
            if mark not in visited:
                visited.add(mark)
                if not cannot_improve(done, branch_steps):
                    expand(branch_zones, done, branch_steps)

    try:
        expand([replace(zone) for zone in zones], {}, ())
    except _Exhausted:
        budget['truncated'] = True
    return best, budget


def _advance(drafts, zones, geometry, start_step, turns, strict):
    """在影子区表上逐步执行；strict 时核验外部方案字段、依赖和落址。"""
    by_id = {draft['id']: draft for draft in drafts}
    shadow = [replace(zone) for zone in zones]
    done = {}
    entries = []
    for turn in turns:
        step = start_step + len(entries) + 1
        if not isinstance(turn, dict) or turn.get('turn') not in ('append', 'close'):
            raise Rejected('schedule', f'第 {step} 步类型无效', 400)
        if strict and 'step' in turn and turn['step'] != step:
            raise Rejected('schedule', f'第 {step} 步步号与方案不符', 400)
        if turn['turn'] == 'close':
            index = turn.get('zone')
            if type(index) is not int or not 0 <= index < geometry.zones:
                raise Rejected('schedule', f'第 {step} 步区号无效', 400)
            if strict and turn.keys() - {'step', 'turn', 'zone'}:
                raise Rejected('schedule', f'第 {step} 步含未知字段', 400)
            try:
                shadow[index].close()
            except Rejected as failure:
                raise Rejected('schedule', f'第 {step} 步无法关闭：{failure}', 409) from failure
            entries.append({'step': step, 'turn': 'close', 'zone': index})
            continue
        request_id = turn.get('request')
        draft = by_id.get(request_id) if isinstance(request_id, str) else None
        if draft is None:
            raise Rejected('schedule', f'第 {step} 步请求编号无效', 400)
        if request_id in done:
            raise Rejected('schedule', f'第 {step} 步重复完成请求 {request_id}', 400)
        missing = [depend for depend in draft['depends'] if depend not in done]
        if missing:
            raise Rejected('schedule', f'第 {step} 步依赖未完成：{", ".join(missing)}', 409)
        if strict:
            for key in ('kind', 'blocks', 'zone'):
                if key in turn and turn[key] != draft[key]:
                    raise Rejected('schedule', f'第 {step} 步的 {key} 与请求不符', 400)
            if turn.keys() - {'step', 'turn', 'request', 'kind', 'blocks', 'zone', 'places'}:
                raise Rejected('schedule', f'第 {step} 步含未知字段', 400)
        actor = Allocator(geometry, shadow, pinned=draft['zone'])
        try:
            locations = actor.reserve(draft['blocks'])
        except Rejected as failure:
            raise Rejected('schedule', f'第 {step} 步无法落址：{failure}', 409) from failure
        done[request_id] = step
        shadow = actor.zones
        record = {'step': step, 'turn': 'append', 'request': request_id,
                  'kind': draft['kind'], 'blocks': draft['blocks'],
                  'places': [{'zone': location.zone, 'slot': location.slot} for location in locations]}
        if strict and 'places' in turn and turn['places'] != record['places']:
            raise Rejected('schedule', f'第 {step} 步落址与当前介质不符', 409)
        entries.append(record)
    return entries, done


def _common(device, raw):
    if 'requests' not in raw:
        raise Rejected('argument', '请求须提供待发清单', 400)
    drafts, horizon = _requests(raw, device.geometry)
    start_step = integer(raw.get('start_step', 0), '起始步', 0, horizon - 1)
    return drafts, horizon, start_step, _limit(raw)


def schedule(conn, device, raw):
    from .zone_table import load_zones
    parameters(raw, ('requests',), ('start_step', 'limit', 'token'))
    drafts, horizon, start_step, limit = _common(device, raw)
    token = _token(device, drafts, start_step, limit)
    if 'token' in raw and raw['token'] != token:
        raise Rejected('stale_schedule', '介质已变化，排程起点不再是当前方案，请重新预览')
    zones = load_zones(conn, device)
    best, budget = _plan(drafts, zones, device.geometry, start_step, limit)
    entries, done = _advance(drafts, zones, device.geometry, start_step, best['steps'], strict=False)
    score = _score(done, drafts)
    if score != best['score']:
        raise RuntimeError('schedule replay diverged from search')
    potential = _potential(done, drafts, start_step + len(entries) + 1)
    return {
        'revision': device.revision, 'token': token,
        'window': {'start_step': start_step, 'deadline': horizon, 'steps': len(entries)},
        'objective': {'critical_writes': score[0], 'background_blocks': score[1]},
        'potential': {'critical_writes': potential[0], 'background_blocks': potential[1],
                      'critical_writes_gap': potential[0] - score[0],
                      'background_blocks_gap': potential[1] - score[1]},
        'search': {'complete': not budget['truncated'], 'truncated': budget['truncated'],
                   'explored': budget['explored'], 'limit': limit},
        'schedule': entries,
        'unmet': [{'id': draft['id'], 'kind': draft['kind'], 'blocks': draft['blocks'],
                   'deadline': draft['deadline'], 'depends': draft['depends']}
                  for draft in sorted(drafts, key=lambda item: item['id']) if draft['id'] not in done],
    }, False


def replay(conn, device, raw):
    from .zone_table import load_zones
    parameters(raw, ('requests', 'schedule', 'token'), ('start_step', 'limit'))
    drafts, horizon, start_step, limit = _common(device, raw)
    token = _token(device, drafts, start_step, limit)
    if raw['token'] != token:
        raise Rejected('stale_schedule', '介质已变化，排程起点不再是当前方案，请重新预览')
    turns = raw['schedule']
    if not isinstance(turns, list) or any(not isinstance(turn, dict) for turn in turns):
        raise Rejected('argument', '方案须为步骤列表', 400)
    entries, done = _advance(drafts, load_zones(conn, device), device.geometry, start_step, turns, strict=True)
    score = _score(done, drafts)
    potential = _potential(done, drafts, start_step + len(entries) + 1)
    return {'revision': device.revision, 'token': token, 'valid': True,
            'window': {'start_step': start_step, 'deadline': horizon, 'steps': len(entries)},
            'objective': {'critical_writes': score[0], 'background_blocks': score[1]},
            'potential': {'critical_writes': potential[0], 'background_blocks': potential[1],
                          'critical_writes_gap': potential[0] - score[0],
                          'background_blocks_gap': potential[1] - score[1]},
            'unmet': [{'id': draft['id'], 'kind': draft['kind'], 'blocks': draft['blocks'],
                       'deadline': draft['deadline'], 'depends': draft['depends']}
                      for draft in sorted(drafts, key=lambda item: item['id']) if draft['id'] not in done],
            'schedule': entries}, False

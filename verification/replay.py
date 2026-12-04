"""独立复现：仅凭一次验收输出（报告 JSON）重放请求，定位首次偏离。

报告里的 trail 记录每次请求的方法、路径模板、请求体和实现的原始响应；
重放会在全新的临时介质上重新执行同一请求序列，逐步比对原始响应。
- 每一步都能一致复现：说明分歧可重复，重放到记录中标记的分歧步即停。
- 中间某步无法复现：报告该步，因为此时“首次偏离”不再是原先那一步。
"""

import json

from .harness import Harness
from .model import Geometry


def _normalize(value, device):
    """设备 ID 与计划令牌都绑定了介质身份，重放时按占位符比较其余内容。"""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if device:
        text = text.replace(device, '$DEVICE')
    parsed = json.loads(text)
    if isinstance(parsed, dict) and isinstance(parsed.get('token'), str):
        parsed['token'] = '$TOKEN'
    return parsed


def replay(report, branch=None):
    trail = report.get('trail')
    if not trail:
        return {'ok': False, 'reason': '报告不含 trail，无法重放'}
    if isinstance(trail, dict):
        branch = branch or next(iter(trail))
        trail = trail[branch]
    if not trail:
        return {'ok': False, 'reason': f'报告不含可重放的分支 {branch}'}
    geometry = Geometry(**trail[0]['request']['geometry'])
    harness = Harness(geometry, name=trail[0]['request']['name'])
    state = {'first_recorded_divergence': None, 'reproduced_steps': 0, 'mismatch': None,
             'tokens': {}}
    try:
        recorded_device = None
        for entry in trail:
            live = _execute(harness, entry, state)
            status, payload = live['status'], live['response']
            if entry['kind'] == 'provision':
                harness.device = payload['id'] if status == 201 else None
                recorded_device = entry['response'].get('id')
            recorded_status = entry.get('status', 200)
            if live['status'] != recorded_status:
                state['mismatch'] = {'step': entry['n'], 'field': 'status',
                                     'recorded': recorded_status, 'live': live['status']}
                break
            if 'response' not in entry:
                state['reproduced_steps'] += 1
                continue
            if entry['kind'] == 'observe' and entry['action'] == 'plan' \
                    and entry['response'].get('token'):
                # 令牌绑定介质身份；同一份预览在重放里应改用重放自己算出的令牌。
                state['tokens'][entry['response']['token']] = live['response'].get('token')
            if _normalize(live['response'], harness.device) != \
                    _normalize(entry['response'], recorded_device):
                state['mismatch'] = {'step': entry['n'], 'field': 'response',
                                     'recorded': entry['response'],
                                     'live': live['response']}
                break
            state['reproduced_steps'] += 1
            if entry.get('diverged'):
                state['first_recorded_divergence'] = {
                    'step': entry['n'], 'action': entry['action'],
                    'request': entry.get('request'),
                    'expected': entry.get('expected'), 'actual': entry.get('actual')}
                break
        else:
            if state['first_recorded_divergence'] is None:
                state['first_recorded_divergence'] = report.get('divergence')
    finally:
        harness.shutdown()
    if state['first_recorded_divergence'] is None:
        state['first_recorded_divergence'] = report.get('divergence')
        if state['first_recorded_divergence'] is not None:
            state['note'] = '轨迹里没有标记分歧的请求；按报告顶层的分歧记录定位'
    return {'ok': state['mismatch'] is None, **state, 'branch': branch,
            'reproduced': state['reproduced_steps'] == len(trail)}


def _execute(harness, entry, state):
    if entry['kind'] == 'restart':
        harness._stop()
        harness._start()
        return {'status': 200, 'response': {}}
    path = entry['path'].replace('$DEVICE', harness.device) if harness.device else entry['path']
    body = entry.get('request')
    if entry['kind'] == 'command' and entry['action'] == 'clean' and isinstance(body, dict):
        body = {**body, 'token': state['tokens'].get(body['token'], body['token'])}
    status, payload = (harness._send('POST', path, body)
                       if entry['method'] == 'POST' else harness._send('GET', path))
    return {'status': status, 'response': payload}


def replay_file(path):
    with open(path, encoding='utf-8') as source:
        return replay(json.load(source))

"""真实 HTTP 验收访问器：每次交换都进入可重放轨迹，并与独立模型比较。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .model import Denied, Model

def _quiet_logs():
    from windstep.http_surface import Handler
    Handler.log_message = lambda self, *args, **kwargs: None  # 验收输出只保留 JSON 结论


_quiet_logs()

PREFIX = '/api/windstep'
_STATUS = {'argument': 400, 'range': 400}
_STATUS.update({code: 409 for code in
                ('no_tail', 'open_limit', 'active_limit', 'zone_phase', 'live_data', 'stale_plan')})


class Divergence(AssertionError):
    def __init__(self, step, action, label, expected, actual, trail):
        self.step = step
        self.action = action
        self.label = label
        self.expected = expected
        self.actual = actual
        self.trail = trail
        super().__init__(f'步骤 {step}（{action}）在“{label}”首次偏离预期')


def comparable(value):
    return json.loads(json.dumps(value, ensure_ascii=False, sort_keys=True))


def geometry_fields(geometry):
    return {'zones': geometry.zones, 'span': geometry.span, 'capacity': geometry.capacity,
            'block_bytes': geometry.block_bytes, 'logical_blocks': geometry.logical_blocks,
            'open_limit': geometry.open_limit, 'active_limit': geometry.active_limit}


class Harness:
    """每个 harness 拥有独立临时介质；重启复用同一文件。"""

    def __init__(self, geometry, name='验收设备'):
        self.geometry = geometry
        self.model = Model.provision(geometry)
        self.name = name
        self.trail = []
        self.step = 0
        self.device = None
        self.journal_cursor = 0
        self.previews = {}
        self.coverage = {'phases': [], 'commands': {}, 'refusals': {},
                         'refusals_journal_only': [], 'restarts': 0}
        self._temp = TemporaryDirectory(prefix='windstep-verify-')
        self.state_path = Path(self._temp.name) / 'media.sqlite3'
        self._server = None
        self._worker = None
        self._start()

    # ---- 服务生命周期 ----

    def _start(self):
        from windstep.server import make_server
        self._server = make_server(self.state_path, 0)
        self._worker = Thread(target=self._server.serve_forever, kwargs={'poll_interval': 0.02})
        self._worker.start()
        self._url = f'http://127.0.0.1:{self._server.server_port}'

    def _stop(self):
        self._server.shutdown()
        self._worker.join()
        self._server.server_close()

    def restart(self):
        self._stop()
        self._start()
        self.coverage['restarts'] += 1
        self.step += 1
        self.trail.append({'n': self.step, 'kind': 'restart', 'action': 'restart'})
        self.check_all()

    def shutdown(self):
        try:
            self._stop()
        finally:
            self._temp.cleanup()

    # ---- 原始交换 ----

    def _send(self, method, path, body=None):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        request = Request(self._url + path, data=data, method=method,
                          headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def _observe(self, action, query=''):
        self.step += 1
        path = f'{PREFIX}/devices/{self.device}/{action}{query}'
        status, payload = self._send('GET', path)
        entry = {'n': self.step, 'kind': 'observe', 'action': action, 'query': query,
                 'method': 'GET', 'path': self.device_path(path), 'status': status, 'response': payload}
        self.trail.append(entry)
        return entry

    def _command(self, action, request_body):
        self.step += 1
        path = f'{PREFIX}/devices/{self.device}/{action}'
        status, payload = self._send('POST', path, request_body)
        entry = {'n': self.step, 'kind': 'command', 'action': action, 'query': '',
                 'method': 'POST', 'path': self.device_path(path), 'request': request_body,
                 'status': status, 'response': payload}
        self.trail.append(entry)
        return entry

    def device_path(self, path):
        return path.replace(self.device, '$DEVICE', 1) if self.device else path

    def fail(self, entry, label, expected, actual):
        entry['diverged'] = True
        entry['expected'] = comparable(expected)
        entry['actual'] = comparable(actual)
        raise Divergence(entry['n'], entry['action'], label,
                         comparable(expected), comparable(actual), list(self.trail))

    def expect(self, entry, label, expected, actual):
        entry.setdefault('expected', comparable(expected))
        entry.setdefault('actual', comparable(actual))
        if entry['expected'] != entry['actual']:
            self.fail(entry, label, expected, actual)

    # ---- 创建 ----

    def provision(self):
        self.step += 1
        body = {'name': self.name, 'geometry': geometry_fields(self.geometry)}
        status, payload = self._send('POST', f'{PREFIX}/devices', body)
        entry = {'n': self.step, 'kind': 'provision', 'action': 'provision', 'query': '',
                 'method': 'POST', 'path': f'{PREFIX}/devices', 'request': body,
                 'status': status, 'response': payload}
        self.trail.append(entry)
        if status != 201:
            self.fail(entry, '创建工作区状态码', 201, status)
        self.device = payload['id']
        self.model.accepted('provision', geometry_fields(self.geometry), changed=False)
        self.expect(entry, '创建工作区',
                    {'name': self.name, 'revision': 0, 'geometry': geometry_fields(self.geometry)},
                    {key: payload[key] for key in ('name', 'revision', 'geometry')})
        return payload

    # ---- 命令：独立判定 → HTTP → 回执 / 拒绝 / 物理状态 ----

    def append(self, start, encoded, zone=None):
        blocks = [bytes.fromhex(encoded[pos:pos + 2 * self.geometry.block_bytes])
                  for pos in range(0, len(encoded), 2 * self.geometry.block_bytes)]
        body = {'start': start, 'hex': encoded, 'zone': zone}
        request = {'start': start, 'hex': encoded}
        if zone is not None:
            request['zone'] = zone
        try:
            expected = self.model.append(start, blocks, zone)
            failure = None
        except Denied as denied:
            expected, failure = None, denied.code
        entry = self._command('append', request)
        return self.settle(entry, 'append', expected, failure)

    def trim(self, start, count):
        try:
            expected = self.model.trim(start, count)
            failure = None
        except Denied as denied:
            expected, failure = None, denied.code
        entry = self._command('trim', {'start': start, 'count': count})
        return self.settle(entry, 'trim', expected, failure)

    def close(self, zone):
        return self._zone_command('close', zone)

    def finish(self, zone):
        return self._zone_command('finish', zone)

    def reset(self, zone):
        return self._zone_command('reset', zone)

    def _zone_command(self, action, zone):
        try:
            expected = getattr(self.model, action)(zone)
            failure = None
        except Denied as denied:
            expected, failure = None, denied.code
        entry = self._command(action, {'zone': zone})
        return self.settle(entry, action, expected, failure)

    def clean(self, zone, token):
        """令牌可接与否由独立模型判定：仅当令牌仍是该区最近一次预览，
        且当前计划与预览时的计划完全一致，才预期接受；否则预期 stale_plan。"""
        known = self.previews.get(zone)
        current = self._plan_view(self.model.plan(zone), self.model.revision)
        accept = (known is not None and known['token'] == token
                  and known['signature'] == plan_signature(current))
        try:
            expected = self.model.clean(zone, accept=accept)
            failure = None
        except Denied as denied:
            expected, failure = None, denied.code
        entry = self._command('clean', {'zone': zone, 'token': token})
        result = self.settle(entry, 'clean', expected, failure)
        if result['outcome'] == 'accepted':
            self.previews.pop(zone, None)
        return result

    def settle(self, entry, action, expected, failure):
        expected_status = 200 if failure is None else _STATUS[failure]
        entry['expected_status'] = expected_status
        if entry['status'] != expected_status:
            self.fail(entry, f'{action} 状态码', expected_status, entry['status'])
        payload = entry['response']

        if failure is not None:
            if payload.get('code') != failure:
                self.fail(entry, f'{action} 拒绝原因', failure, payload.get('code'))
            revision_before = self.model.revision
            self.coverage['commands'][action] = self.coverage['commands'].get(action, 0) + 1
            self.coverage['refusals'][failure] = self.coverage['refusals'].get(failure, 0) + 1
            self.model.refused(action, failure)
            receipt = {'code': failure, 'revision': self.model.revision, 'seq': self.model.seq}
            entry['expected'] = comparable(receipt)
            entry['actual'] = comparable({key: payload.get(key)
                                         for key in ('code', 'revision', 'seq')})
            self.expect(entry, f'{action} 拒绝回执', receipt, entry['actual'])
            appended = self.journal_delta()
            self.refusal_journal_only(entry, action, failure, revision_before, appended)
            self.check_all(journal=False)
            return {'outcome': 'refused', **receipt}

        changed = action != 'trim' or bool(expected['released'])
        self.coverage['commands'][action] = self.coverage['commands'].get(action, 0) + 1
        receipt = {'status': 200, 'payload': expected,
                   'revision': self.model.revision + (1 if changed else 0),
                   'seq': self.model.seq + 1}
        body = {key: value for key, value in payload.items() if key not in ('revision', 'seq')}
        if body != expected:
            self.fail(entry, f'{action} 回执主体', expected, body)
        if payload.get('revision') != receipt['revision'] or payload.get('seq') != receipt['seq']:
            self.fail(entry, f'{action} 回执修订',
                      {'revision': receipt['revision'], 'seq': receipt['seq']},
                      {'revision': payload.get('revision'), 'seq': payload.get('seq')})
        entry['expected'] = comparable(receipt)
        entry['actual'] = comparable({'status': entry['status'], 'payload': body,
                                     'revision': payload.get('revision'), 'seq': payload.get('seq')})
        self.model.accepted(action, expected, changed=changed)
        self.journal_delta()
        self.check_all(journal=False)
        return {'outcome': 'accepted', **receipt}

    # ---- 观察与日志 ----

    def layout(self):
        entry = self._observe('layout')
        expected = {'revision': self.model.revision,
                    'totals': self.model.layout()['totals'], 'zones': self.model.layout()['zones']}
        actual = {'revision': entry['response'].get('device', {}).get('revision'),
                  'totals': entry['response'].get('totals'),
                  'zones': entry['response'].get('zones')}
        self.expect(entry, 'layout', expected, actual)
        for row in entry['response']['zones']:
            if row['phase'] not in self.coverage['phases']:
                self.coverage['phases'].append(row['phase'])
        return entry['response']

    def read(self, start, count):
        try:
            expected_blocks = self.model.read(start, count)['blocks']
            failure = None
        except Denied as denied:
            expected_blocks, failure = None, denied.code
        entry = self._observe('read', f'?start={start}&count={count}')
        if failure is not None:
            if entry['status'] != _STATUS[failure] or entry['response'].get('code') != failure:
                self.fail(entry, '读取拒绝', {'status': _STATUS[failure], 'code': failure},
                          {'status': entry['status'], 'code': entry['response'].get('code')})
            entry['expected'] = {'status': _STATUS[failure], 'code': failure}
            entry['actual'] = {'status': entry['status'], 'code': entry['response'].get('code')}
            return None
        expected = {'revision': self.model.revision, 'blocks': expected_blocks}
        actual = {'revision': entry['response'].get('revision'), 'blocks': entry['response'].get('blocks')}
        self.expect(entry, '读取', expected, actual)
        return entry['response']

    def zone(self, index):
        entry = self._observe('zone', f'?zone={index}')
        expected = self._zone_view(self.model.inspect(index))
        actual = self._zone_view(entry['response'])
        self.expect(entry, f'区 {index} 物理块', expected, actual)
        return entry['response']

    def _zone_view(self, payload):
        zone = payload['zone']
        blocks = [{'slot': cell['slot'], 'first_logical': cell['first_logical'],
                   'logical': cell['logical'], 'bytes': cell['bytes'],
                   'physical': cell['physical']} for cell in payload['blocks']]
        return {'revision': payload['revision'], 'zone': zone, 'blocks': blocks}

    def plan(self, index):
        entry = self._observe('plan', f'?zone={index}')
        try:
            expected = self.model.plan(index)
            failure = None
        except Denied as denied:
            expected, failure = None, denied.code
        if failure is not None:
            if entry['status'] != _STATUS[failure] or entry['response'].get('code') != failure:
                self.fail(entry, '整理预览拒绝', {'status': _STATUS[failure], 'code': failure},
                          {'status': entry['status'], 'code': entry['response'].get('code')})
            entry['expected'] = {'status': _STATUS[failure], 'code': failure}
            entry['actual'] = {'status': entry['status'], 'code': entry['response'].get('code')}
            return None
        expected_view = self._plan_view(expected, self.model.revision)
        actual_view = self._plan_view(entry['response'], entry['response'].get('revision'))
        self.expect(entry, f'区 {index} 整理计划', expected_view, actual_view)
        if not entry['response']['eligible']:
            self.previews.pop(index, None)
            return {'token': None, 'signature': plan_signature(expected_view),
                    'response': entry['response']}
        self.previews[index] = {'token': entry['response']['token'],
                                'signature': plan_signature(expected_view)}
        return {'token': entry['response']['token'], 'signature': plan_signature(expected_view),
                'response': entry['response']}

    def _plan_view(self, plan, revision):
        view = {'revision': revision, 'zone': plan['zone'], 'generation': plan['generation'],
                'live': plan['live'], 'stale': plan['stale'], 'eligible': plan['eligible']}
        if plan.get('blocked'):
            blocked = plan['blocked']
            view['blocked'] = blocked['code'] if isinstance(blocked, dict) else blocked
        if plan['eligible']:
            view['net_tail'] = plan['net_tail']
            view['moves'] = [{'logical': move['logical'], 'from_slot': move['from_slot'],
                              'to': move['to']} for move in plan['moves']]
        return view

    def refusal_journal_only(self, entry, action, code, revision_before, appended):
        """被拒命令只追加日志：介质物理与布局不变，日志恰好加一条。"""
        if len(appended) != 1:
            self.fail(entry, '拒绝日志条数', 1, len(appended))
        record = appended[0]
        expected = {'outcome': 'refused', 'command': action,
                    'revision': revision_before, 'details': {'code': code}}
        actual = {'outcome': record['outcome'], 'command': record['command'],
                  'revision': record['revision'], 'details': record['details']}
        if actual != comparable(expected):
            self.fail(entry, '拒绝只追加日志', comparable(expected), actual)
        entry['expected']['journal'] = expected
        entry['actual']['journal'] = actual
        if entry['actual']['revision'] == revision_before:
            self.coverage.setdefault('refusals_journal_only', []).append(
                {'action': action, 'code': code, 'seq': entry['actual']['seq']})

    def journal_delta(self):
        after = self.journal_cursor
        entries = []
        while True:
            entry = self._observe('journal', f'?after={after}&limit=100')
            payload = entry['response']
            entries.extend(payload['entries'])
            after = payload['next']
            if not payload['more']:
                break
        normalized = [{'seq': item['seq'], **_journal_view(item)} for item in entries]
        expected = [{'seq': index + 1, **_journal_view(record)}
                    for index, record in enumerate(self.model.journal)][self.journal_cursor:]
        entry['expected'] = comparable(expected)
        entry['actual'] = comparable(normalized)
        self.expect(entry, '命令日志增量', expected, normalized)
        self.journal_cursor = after
        return normalized

    def check_all(self, journal=True):
        # 检查本身逐项入轨迹，label 只用于调用处可读性。
        self.layout()
        for index in range(self.geometry.zones):
            self.zone(index)
        self.read(0, self.geometry.logical_blocks)
        if journal:
            self.journal_delta()


def _journal_view(record):
    details = record['details']
    if record['outcome'] == 'refused':
        details = {'code': details['code']}
    return {'command': record['command'], 'outcome': record['outcome'],
            'revision': record['revision'], 'details': details}


def plan_signature(view):
    return json.dumps(view, sort_keys=True, ensure_ascii=False)

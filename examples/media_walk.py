import argparse
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from windstep.protocol import PREFIX
from windstep.server import make_server


GEOMETRY = {'zones': 4, 'span': 6, 'capacity': 4, 'block_bytes': 4,
            'logical_blocks': 48, 'open_limit': 1, 'active_limit': 2}


class Walk:
    def __init__(self, url, device=None):
        self.url = f'{url}{PREFIX}/devices'
        self.device = device

    def call(self, action='', *, query='', body=None, status=200):
        path = f'/{self.device}/{action}' if action else ''
        data = None if body is None else json.dumps(body).encode()
        request = Request(self.url + path + query, data=data, headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            result = json.load(response)
            ensure(response.status == status, (response.status, status, result))
        return result

    def provision(self, name='砂纹介质', geometry=None):
        result = self.call(body={'name': name, 'geometry': geometry or GEOMETRY}, status=201)
        self.device = result['id']
        return result

    def write(self, start, encoded, zone=None, status=200):
        body = {'start': start, 'hex': encoded}
        if zone is not None:
            body['zone'] = zone
        return self.call('append', body=body, status=status)

    def read(self, start=0, count=4):
        return self.call('read', query=f'?start={start}&count={count}')

    def layout(self):
        return self.call('layout')


def ensure(condition, evidence):
    if not condition:
        raise AssertionError(evidence)


@contextmanager
def serve(path):
    with make_server(path, 0) as server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.03})
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            worker.join()


def provision(walk):
    device = walk.provision()
    invalid = walk.call(body={'name': '几何冲突', 'geometry': {**GEOMETRY, 'active_limit': 1, 'open_limit': 2}}, status=400)
    ensure(walk.call()['devices'] == [device] and invalid['code'] == 'argument', invalid)
    totals = walk.layout()['totals']
    ensure(totals['tail'] == 16 and totals['gap'] == 8, totals)
    return {'revision': device['revision'], 'tail': totals['tail'], 'gap': totals['gap']}


def append(walk):
    write = walk.write(0, 'a1a2a3a4' * 5)
    spots = [block['physical'] for block in write['blocks']]
    ensure(spots == [0, 1, 2, 3, 6], spots)
    before = walk.layout()
    denied = walk.write(0, 'b1b2b3b4' * 4, zone=1, status=409)
    ensure(denied['code'] == 'no_tail' and walk.layout() == before, denied)
    denied_open = walk.write(9, '08080808', zone=2, status=409)
    ensure(denied_open['code'] == 'open_limit' and walk.layout() == before, denied_open)
    invalid = walk.write(47, '11223344' * 2, status=400)
    ensure(invalid['code'] == 'range', invalid)
    return {'spots': spots, 'refused': [denied['code'], denied_open['code']]}


def read(walk):
    walk.write(1, '00000000f1f2f3f4')
    walk.write(2, '08070605')
    blocks = walk.read()['blocks']
    encoded = [block['hex'] for block in blocks]
    ensure(encoded == [None, '00000000', '08070605', None], blocks)
    invalid = walk.call('read', query='?start=47&count=2', status=400)
    ensure(invalid['code'] == 'range', invalid)
    return {'blocks': encoded, 'current_slot': blocks[2]['location']['slot']}


def trim(walk):
    walk.write(0, 'baff1100' * 2)
    result = walk.call('trim', body={'start': 1, 'count': 2})
    same = walk.call('trim', body={'start': 1, 'count': 1})
    bad = walk.call('trim', body={'start': 0, 'count': 0}, status=400)
    state = walk.layout()
    ensure(result['released'] == [1] and result['revision'] == same['revision'], result)
    ensure(state['zones'][0]['pointer'] == 2 and state['totals']['stale'] == 1 and bad['code'] == 'argument', state)
    return {'released': result['released'], 'pointer': 2, 'unchanged_revision': same['revision']}


def close(walk):
    walk.write(0, 'afaf0101', zone=0)
    walk.call('close', body={'zone': 0})
    walk.write(1, 'bfbf0202', zone=1)
    wrong = walk.call('close', body={'zone': 0}, status=409)
    walk.call('close', body={'zone': 1})
    capped = walk.write(2, 'cfcf0303', zone=2, status=409)
    resumed = walk.write(3, 'dfdf0404', zone=0)
    ensure(resumed['blocks'][0]['slot'] == 1 and wrong['code'] == 'zone_phase' and capped['code'] == 'active_limit', capped)
    return {'reopened_slot': 1, 'blocked': capped['code']}


def finish(walk):
    walk.write(0, 'a5a5bbbb', zone=0)
    walk.call('finish', body={'zone': 0})
    denied = walk.write(1, 'a5a5bbbb', zone=0, status=409)
    state = walk.layout()
    ensure(state['totals']['stranded'] == 3 and state['totals']['active'] == 0 and denied['code'] == 'no_tail', state)
    ensure(walk.read(0, 1)['blocks'][0]['hex'] == 'a5a5bbbb', state)
    return {'stranded': 3, 'active': 0}


def reset(walk):
    walk.write(0, 'aabbccdd', zone=0)
    denied = walk.call('reset', body={'zone': 0}, status=409)
    walk.call('trim', body={'start': 0, 'count': 1})
    reset_result = walk.call('reset', body={'zone': 0})
    spot = walk.write(0, '11223344', zone=0)['blocks'][0]
    ensure(denied['code'] == 'live_data' and reset_result['generation'] == 1 and (spot['physical'], spot['generation']) == (0, 1), spot)
    return {'reused_physical': spot['physical'], 'generation': spot['generation']}


def preload_cleaning(walk):
    walk.write(0, '0102030400000000')
    walk.write(0, '05060708')
    walk.call('finish', body={'zone': 0})


def clean_plan(walk):
    walk.write(0, '01020304')
    blocked = walk.call('plan', query='?zone=0')
    ensure(not blocked['eligible'] and blocked['blocked']['code'] == 'open_limit', blocked)
    walk.call('finish', body={'zone': 0})
    plan = walk.call('plan', query='?zone=0')
    ensure(plan['eligible'] and plan['net_tail'] == 3 and plan['moves'][0]['to']['physical'] == 6, plan)
    return {'reason': blocked['blocked']['code'], 'net_tail': plan['net_tail']}


def clean_commit(walk):
    preload_cleaning(walk)
    earlier = walk.call('plan', query='?zone=0')
    walk.write(9, '99990000', zone=1)
    before = walk.layout()
    stale = walk.call('clean', body={'zone': 0, 'token': earlier['token']}, status=409)
    ensure(stale['code'] == 'stale_plan' and walk.layout() == before, stale)
    new = walk.call('plan', query='?zone=0')
    applied = walk.call('clean', body={'zone': 0, 'token': new['token']})
    read_result = walk.read(0, 2)['blocks']
    after = walk.layout()
    ensure([block['hex'] for block in read_result] == ['05060708', '00000000'], read_result)
    ensure(applied['moved'] == 2 and after['zones'][0]['generation'] == 1 and after['zones'][0]['pointer'] == 0, after)
    ensure(after['totals']['tail'] - before['totals']['tail'] == new['net_tail'], new)
    return {'moved': applied['moved'], 'stale_rejected': stale['code'], 'net_tail': new['net_tail']}


def layout(walk):
    preload_cleaning(walk)
    view = walk.call('layout', query='?zone=0')
    zone = walk.call('zone', query='?zone=0')
    invalid = walk.call('zone', query='?zone=5', status=400)
    ensure(view['detail'] == zone and invalid['code'] == 'argument', view)
    claims = [block['logical'] for block in zone['blocks']]
    ensure(claims == [None, 1, 0] and zone['zone']['stranded'] == 1 and zone['zone']['gap'] == 2, zone)
    return {'references': claims, 'stranded': 1, 'gap': 2}


def account(walk):
    preload_cleaning(walk)
    totals = walk.layout()['totals']
    ensure(sum(totals[key] for key in ('live', 'stale', 'tail', 'stranded', 'gap')) == 24, totals)
    ensure([totals[key] for key in ('live', 'stale', 'tail', 'stranded', 'gap')] == [2, 1, 12, 1, 8], totals)
    ensure(walk.call('layout', query='?view=1', status=400)['code'] == 'argument', totals)
    return totals


def journal(walk):
    accepted = walk.write(0, 'a0a0a0a0')
    denied = walk.call('reset', body={'zone': 0}, status=409)
    first = walk.call('journal', query='?after=0&limit=2')
    second = walk.call('journal', query=f'?after={first["next"]}&limit=2')
    invalid = walk.call('journal', query='?after=0&limit=0', status=400)
    ensure(first['more'] and not second['more'] and invalid['code'] == 'argument', second)
    final = second['entries'][0]
    ensure(final['outcome'] == 'refused' and final['seq'] == denied['seq'] and final['revision'] == accepted['revision'], final)
    return {'accepted_seq': accepted['seq'], 'refused_seq': final['seq'], 'shared_revision': final['revision']}


def _schedule_start(walk, flavour):
    """两台设备区态相同、可追加槽同为 12，只差开放区剩余名额（2 对 3）。"""
    closed = 2 if flavour == 'tight' else 3
    walk.write(1, 'bb' * 4 * closed, zone=1)
    walk.call('close', body={'zone': 1})
    walk.write(0, 'aa' * (8 if flavour == 'tight' else 4), zone=0)
    return walk.layout()['totals']


SCHEDULE_REQUESTS = [
    {'id': 'long', 'blocks': 2, 'kind': 'critical', 'deadline': 2, 'zone': 0},
    {'id': 'small', 'blocks': 1, 'kind': 'background', 'deadline': 3},
    {'id': 'follow', 'blocks': 1, 'kind': 'background', 'deadline': 4, 'depends': ['small']},
]

NAIVE_ORDER = [{'turn': 'append', 'request': 'small', 'kind': 'background', 'blocks': 1},
               {'turn': 'append', 'request': 'long', 'kind': 'critical', 'blocks': 2, 'zone': 0},
               {'turn': 'append', 'request': 'follow', 'kind': 'background', 'blocks': 1}]


def schedule(walk):
    tight = _schedule_start(walk, 'tight')
    plan = walk.call('schedule', body={'requests': SCHEDULE_REQUESTS})
    order = [step.get('request') for step in plan['schedule']]
    ensure(tight['tail'] == 12 and order == ['long', 'small', 'follow'] and
           plan['objective'] == {'critical_writes': 1, 'background_blocks': 2}, plan)
    before = walk.layout()
    narrow = walk.call('schedule', body={'requests': SCHEDULE_REQUESTS, 'limit': 1})
    ensure(narrow['search']['truncated'] and narrow['search']['complete'] is False, narrow)
    refused = walk.call('schedule-replay', body={'requests': SCHEDULE_REQUESTS, 'schedule': NAIVE_ORDER,
                                                 'token': plan['token']}, status=409)
    replay = walk.call('schedule-replay', body={'requests': SCHEDULE_REQUESTS, 'limit': 1,
                                                'schedule': narrow['schedule'], 'token': narrow['token']})
    ensure(refused['code'] == 'schedule' and replay['valid'] and walk.layout() == before, (refused, replay))
    ensure(replay['objective'] == narrow['objective'] and replay['potential'] == narrow['potential'], replay)
    walk.write(9, '12121212')
    stale = walk.call('schedule-replay', body={'requests': SCHEDULE_REQUESTS,
                                               'schedule': plan['schedule'], 'token': plan['token']}, status=409)
    ensure(stale['code'] == 'stale_schedule', stale)
    return {'tail': tight['tail'], 'objective': plan['objective'], 'order': order,
            'partial': replay['objective'], 'replay_potential': replay['potential'],
            'refusals': [refused['code'], refused['message'], stale['code']]}


def schedule_twin(walk):
    roomy = _schedule_start(walk, 'roomy')
    plan = walk.call('schedule', body={'requests': SCHEDULE_REQUESTS})
    replay = walk.call('schedule-replay', body={'requests': SCHEDULE_REQUESTS, 'schedule': NAIVE_ORDER,
                                                'token': plan['token']})
    ensure(roomy['tail'] == 12 and [step['request'] for step in plan['schedule']] == ['long', 'small', 'follow']
           and replay['objective'] == plan['objective'] == {'critical_writes': 1, 'background_blocks': 2}
           and replay['objective']['background_blocks'] == 2, (roomy, replay))
    return {'tail': roomy['tail'], 'objective': replay['objective'],
            'naive_order': [step['request'] for step in replay['schedule']]}


WALKS = {'provision': provision, 'append': append, 'read': read, 'trim': trim, 'close': close,
         'finish': finish, 'reset': reset, 'clean-plan': clean_plan, 'clean-commit': clean_commit,
         'layout': layout, 'account': account, 'journal': journal,
         'schedule': schedule, 'schedule-twin': schedule_twin}


def run(name):
    with TemporaryDirectory(prefix='windstep-walk-') as temp:
        state_path = Path(temp) / 'media.sqlite3'
        with serve(state_path) as url:
            walk = Walk(url)
            if name != 'provision':
                walk.provision()
            evidence = WALKS[name](walk)
            previous = walk.layout()
            identity = walk.device
        with serve(state_path) as url:
            reopened = Walk(url, identity).layout()
            ensure(reopened == previous, reopened)
        print(json.dumps({'workflow': name, 'reopened': True, 'observed': evidence}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description='通过临时介质走查风阶工作流')
    parser.add_argument('workflow', nargs='?', choices=WALKS)
    args = parser.parse_args()
    for name in [args.workflow] if args.workflow else WALKS:
        run(name)


if __name__ == '__main__':
    main()

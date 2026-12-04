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


def copy(walk):
    # 来源 [0,4)：数据、真实全零块、空洞、数据（与 README 零块安排一致）。
    walk.write(0, 'a1a2a3a400000000')
    walk.write(3, 'c3c3c3c3')
    victim = walk.write(10, 'deadbeef')
    ensure(victim['blocks'][0]['physical'] == 3, victim)
    result = walk.call('copy', body={'start': 0, 'count': 4,
                                     'destinations': [8, 12, 18]})
    ensure((result['copies'], result['blocks'], result['cleared'], result['physical_grains'])
           == (3, 12, 1, 3), result)
    pattern = ['a1a2a3a4', '00000000', None, 'c3c3c3c3']
    ensure([block['hex'] for block in walk.read(0, 4)['blocks']] == pattern, result)
    for dest in (8, 12, 18):
        ensure([block['hex'] for block in walk.read(dest, 4)['blocks']] == pattern, dest)
    # 多个副本与原件共享同一物理块；空洞位置没有落点，受害者映射已被清掉。
    ensure(walk.read(8, 1)['blocks'][0]['location']['physical'] == 0, result)
    ensure(walk.read(12, 1)['blocks'][0]['location']['physical'] == 0, result)
    ensure(walk.read(10, 1)['blocks'][0]['hex'] is None, result)
    # 交叉覆盖：[1,3) 覆盖来源 [0,2)，按批开始快照复制，不得级联。
    cross = walk.call('copy', body={'start': 0, 'count': 2, 'destinations': [1]})
    ensure(cross['linked'] == 2 and cross['holes'] == 0, cross)
    swept = [block['hex'] for block in walk.read(0, 3)['blocks']]
    ensure(swept == ['a1a2a3a4', 'a1a2a3a4', '00000000'], swept)
    denied = walk.call('copy', body={'start': 0, 'count': 2, 'destinations': [5, 6]}, status=400)
    ensure(denied['code'] == 'overlap', denied)
    # 0 区三个物理块仍被多个地址引用；整理按去重物理块搬运一次并改指全部引用。
    plan = walk.call('plan', query='?zone=0')
    ensure(plan['eligible'] and plan['live'] == 3 and plan['references'] == 13, plan)
    applied = walk.call('clean', body={'zone': 0, 'token': plan['token']})
    ensure(applied['moved'] == 3 and applied['physical_written'] == 3
           and applied['references'] == 13, applied)
    after = [block['hex'] for block in walk.read(0, 4)['blocks']]
    ensure(after == ['a1a2a3a4', 'a1a2a3a4', '00000000', 'c3c3c3c3'], after)
    ensure([block['hex'] for block in walk.read(8, 1)['blocks']] == ['a1a2a3a4'], after)
    zone = walk.call('zone', query='?zone=1')
    refs = {block['slot']: block['references'] for block in zone['blocks']
            if block['logical'] is not None}
    ensure(len(refs) == 3 and all(len(values) >= 3 for values in refs.values()), refs)
    return {'copies': result['copies'], 'cleared': result['cleared'],
            'cross_cover_reads': swept, 'overlap_code': denied['code'],
            'clean_moved': applied['moved'], 'clean_references': applied['references']}


WALKS = {'provision': provision, 'append': append, 'read': read, 'trim': trim, 'close': close,
         'finish': finish, 'reset': reset, 'clean-plan': clean_plan, 'clean-commit': clean_commit,
         'layout': layout, 'account': account, 'journal': journal, 'copy': copy}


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

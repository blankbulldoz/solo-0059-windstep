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

    def sweep_plan(self, zones, budget, target, status=200):
        listed = ','.join(str(zone) for zone in zones)
        return self.call('sweep', query=f'?zones={listed}&budget={budget}&target={target}', status=status)

    def sweep(self, zones, budget, target, token, status=200):
        body = {'zones': list(zones), 'budget': budget, 'target': target, 'token': token}
        return self.call('sweep', body=body, status=status)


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


def preload_contention(walk):
    walk.write(0, 'aaaa0001aaaa0002aaaa0003aaaa0004', zone=0)
    walk.call('trim', body={'start': 2, 'count': 2})
    walk.write(4, 'bbbb0005bbbb0006bbbb0007bbbb0008', zone=1)
    walk.call('trim', body={'start': 6, 'count': 2})
    walk.write(8, 'cccc0009cccc000a', zone=2)


def sweep_contend(walk):
    preload_contention(walk)
    first = walk.call('plan', query='?zone=0')
    second = walk.call('plan', query='?zone=1')
    ensure(first['eligible'] and second['eligible'], (first, second))
    targets = [sorted(move['to']['physical'] for move in plan['moves']) for plan in (first, second)]
    ensure(targets[0] == targets[1] == [14, 15], targets)
    short = walk.sweep_plan([0, 1], 4, 5)
    ensure(not short['eligible'] and short['blocked']['code'] == 'space' and short['net_tail'] == 4, short)
    plan = walk.sweep_plan([0, 1], 4, 4)
    ensure(plan['eligible'] and plan['order'] == [0, 1] and plan['moved'] == 4 and plan['net_tail'] == 4, plan)
    ensure(plan['steps'][1]['moves'][0]['to'] == {'zone': 0, 'generation': 1, 'slot': 0, 'physical': 0}, plan)
    walk.call('trim', body={'start': 8, 'count': 1})
    stale = walk.sweep([0, 1], 4, 4, plan['token'], status=409)
    ensure(stale['code'] == 'stale_plan', stale)
    fresh = walk.sweep_plan([0, 1], 4, 4)
    before = walk.layout()
    applied = walk.sweep([0, 1], 4, 4, fresh['token'])
    zones = walk.layout()['zones']
    ensure(applied['revision'] == before['device']['revision'] + 1 and applied['moved'] == 4, applied)
    ensure(applied['cleaned'] == [{'zone': 0, 'generation': 1}, {'zone': 1, 'generation': 1}], applied)
    ensure(zones[0]['phase'] == 'open' and zones[0]['pointer'] == 2 and zones[0]['generation'] == 1, zones)
    ensure(zones[1]['phase'] == 'empty' and zones[2]['phase'] == 'finished', zones)
    ensure(walk.layout()['totals']['tail'] - before['totals']['tail'] == 4, before)
    blocks = walk.read(0, 6)['blocks']
    ensure([block['hex'] for block in blocks] == ['aaaa0001', 'aaaa0002', None, None, 'bbbb0005', 'bbbb0006'], blocks)
    landed = [(blocks[i]['location']['zone'], blocks[i]['location']['slot'], blocks[i]['location']['generation'])
              for i in (0, 1, 4, 5)]
    ensure(landed == [(2, 2, 0), (2, 3, 0), (0, 0, 1), (0, 1, 1)], landed)
    entries = walk.call('journal', query='?after=0&limit=100')['entries']
    sweeps = [entry for entry in entries if entry['command'] == 'sweep']
    ensure([entry['outcome'] for entry in sweeps] == ['refused', 'accepted'], sweeps)
    ensure(sweeps[0]['details']['code'] == 'stale_plan' and sweeps[1]['revision'] == applied['revision'], sweeps)
    return {'contended': targets[0], 'order': plan['order'], 'moved': applied['moved'],
            'net_tail': applied['net_tail'], 'space_blocked': short['blocked']['code'],
            'stale_rejected': stale['code']}


def preload_ordered(walk):
    walk.write(0, 'a0a00001a0a00002a0a00003a0a00004', zone=0)
    walk.call('trim', body={'start': 2, 'count': 2})
    walk.write(4, 'b0b00005b0b00006b0b00007b0b00008', zone=1)
    walk.call('trim', body={'start': 7, 'count': 1})
    walk.write(8, 'c0c00009c0c0000a', zone=2)
    walk.call('trim', body={'start': 9, 'count': 1})
    walk.call('close', body={'zone': 2})
    walk.write(10, 'd0d0000bd0d0000cd0d0000dd0d0000e', zone=3)
    walk.call('trim', body={'start': 10, 'count': 4})


def sweep_order(walk):
    preload_ordered(walk)
    short = walk.sweep_plan([1, 0], 4, 3)
    ensure(not short['eligible'] and short['blocked']['code'] == 'move_budget', short)
    ensure(short['order'] == [0] and short['moved'] == 2 and short['net_tail'] == 2, short)
    partial = walk.sweep([1, 0], 4, 3, short['token'])
    view = walk.layout()
    ensure(partial['cleaned'] == [{'zone': 0, 'generation': 1}] and partial['net_tail'] == 2, partial)
    ensure(view['zones'][0]['phase'] == 'empty' and view['zones'][1]['live'] == 3, view)
    ensure([block['location']['zone'] for block in walk.read(0, 2)['blocks']] == [2, 2], view)
    walk.provision()
    preload_ordered(walk)
    plan = walk.sweep_plan([1, 0], 5, 3)
    ensure(plan['eligible'] and plan['order'] == [0, 1] and plan['moved'] == 5 and plan['net_tail'] == 3, plan)
    ensure(walk.sweep_plan([0, 1], 5, 3)['order'] == [0, 1], plan)
    before = walk.layout()
    applied = walk.sweep([1, 0], 5, 3, plan['token'])
    after = walk.layout()
    zones = after['zones']
    ensure(applied['revision'] == before['device']['revision'] + 1 and applied['moved'] == 5, applied)
    ensure(zones[0]['phase'] == 'open' and zones[0]['pointer'] == 3 and zones[0]['generation'] == 1, zones)
    ensure(zones[1]['phase'] == 'empty' and zones[1]['generation'] == 1, zones)
    ensure(after['totals']['tail'] - before['totals']['tail'] == 3, after)
    blocks = walk.read(0, 7)['blocks']
    ensure([block['hex'] for block in blocks] ==
           ['a0a00001', 'a0a00002', None, None, 'b0b00005', 'b0b00006', 'b0b00007'], blocks)
    landed = [(blocks[i]['location']['zone'], blocks[i]['location']['slot'], blocks[i]['location']['generation'])
              for i in (0, 1, 4, 5, 6)]
    ensure(landed == [(2, 2, 0), (2, 3, 0), (0, 0, 1), (0, 1, 1), (0, 2, 1)], landed)
    capped = walk.sweep_plan([0], 5, 1)
    ensure(not capped['eligible'] and capped['blocked']['code'] == 'quota' and capped['order'] == [], capped)
    entries = walk.call('journal', query='?after=0&limit=100')['entries']
    sweeps = [entry for entry in entries if entry['command'] == 'sweep' and entry['outcome'] == 'accepted']
    ensure(len(sweeps) == 1 and sweeps[0]['revision'] == applied['revision'], sweeps)
    return {'budget_blocked': short['blocked']['code'], 'partial': partial['cleaned'],
            'order': plan['order'], 'moved': applied['moved'], 'net_tail': applied['net_tail'],
            'quota_blocked': capped['blocked']['code']}


WALKS = {'provision': provision, 'append': append, 'read': read, 'trim': trim, 'close': close,
         'finish': finish, 'reset': reset, 'clean-plan': clean_plan, 'clean-commit': clean_commit,
         'layout': layout, 'account': account, 'journal': journal,
         'sweep-contend': sweep_contend, 'sweep-order': sweep_order}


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

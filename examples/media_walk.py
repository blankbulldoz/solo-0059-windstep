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
NEAR_FULL = {'zones': 2, 'span': 2, 'capacity': 2, 'block_bytes': 4,
             'logical_blocks': 8, 'open_limit': 1, 'active_limit': 1}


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

    def retire(self, zone, budget, status=200):
        return self.call('retire', body={'zone': zone, 'budget': budget}, status=status)


def ensure(condition, evidence):
    if not condition:
        raise AssertionError(evidence)


def every(rows, key, value):
    return all(row[key] == value for row in rows)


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


def preload_retirement(walk):
    walk.write(0, '01020304', zone=0)
    walk.write(1, '05060708', zone=0)
    walk.write(2, '090a0b0c', zone=0)
    walk.call('close', body={'zone': 0})
    walk.write(8, '21222324', zone=1)
    walk.call('finish', body={'zone': 1})
    walk.write(9, '31323334', zone=2)
    walk.call('finish', body={'zone': 2})


def retire_start(walk):
    preload_retirement(walk)
    opening = walk.call('zone', query='?zone=0')
    first = walk.retire(0, 1)
    second = walk.retire(0, 1)
    pinned = walk.write(9, '31323334', zone=0, status=409)
    auto = walk.write(10, '41424344')
    retired = walk.layout()['zones'][0]['retirement']
    ensure(opening['zone']['pointer'] == 3 and not first['resumed'] and second['resumed'], second)
    ensure(first['moved'] == 1 and second['moved'] == 1 and retired['cursor'] == 2, retired)
    ensure(retired['phase'] == 'closed' and retired['remaining'] == 1 and retired['copied'] == 2, retired)
    ensure(retired['stale'] == 2 and pinned['code'] == 'retiring', pinned)
    ensure(auto['blocks'][0]['zone'] == 3, auto)
    return {'cursor': retired['cursor'], 'remaining': retired['remaining'], 'pinned': pinned['code'],
            'phase_after_close': retired['phase'], 'auto_zone': auto['blocks'][0]['zone']}


def advance_after_restart(walk):
    run = walk.retire(0, 1)
    saved = walk.read(0, 3)['blocks']
    tail = walk.layout()['zones'][0]
    ensure(run['resumed'] and run['cursor'] == 3 and run['completed'], run)
    ensure([block['hex'] for block in saved] == ['01020304', '05060708', '090a0b0c'], saved)
    ensure(tail['phase'] == 'empty' and tail['generation'] == 1, tail)
    return {'cursor': run['cursor'], 'completed': run['completed'], 'generation': tail['generation']}


retire_start.after_restart = advance_after_restart


def retire_pause(walk):
    preload_retirement(walk)
    first = walk.retire(0, 1)
    walk.write(0, '01020304')
    held = walk.layout()['zones'][0]['retirement']
    blocked = walk.call('reset', body={'zone': 0}, status=409)
    walk.call('trim', body={'start': 1, 'count': 1})
    paused = walk.layout()['zones'][0]['retirement']
    sweep = walk.retire(0, 1)
    tail = walk.call('zone', query='?zone=0')['zone']
    contents = [block['hex'] for block in walk.read(0, 2)['blocks']]
    ensure(first['moved'] == 1 and held['remaining'] == 2 and held['stale'] == 1, held)
    ensure(held['stale_copies'] == 1 and paused['remaining'] == 1, paused)
    ensure(blocked['code'] == 'retiring', blocked)
    ensure(sweep['completed'], sweep)
    ensure(contents == ['01020304', None] and tail['phase'] == 'empty' and tail['generation'] == 1, tail)
    return {'remaining_at_pause': held['remaining'], 'stale_copies': held['stale_copies'],
            'remaining_after_release': paused['remaining'], 'blocked_reset': blocked['code'],
            'completed': sweep['completed']}


def retire_near_full(walk):
    walk.provision(geometry=NEAR_FULL)
    walk.write(0, '01020304', zone=0)
    walk.write(1, '05060708', zone=0)
    walk.write(2, '1112131415161718', zone=1)
    first = walk.retire(0, 1)
    held = walk.layout()['zones'][0]['retirement']
    pinned = walk.write(1, '91929394', zone=0, status=409)
    reset = walk.call('reset', body={'zone': 0}, status=409)
    ensure(first['stopped'] == 'no_tail' and first['moved'] == 0, first)
    ensure(held['remaining'] == 2 and not held['safe_to_reset'], held)
    ensure(pinned['code'] == 'retiring' and reset['code'] == 'retiring', reset)
    return {'stopped': first['stopped'], 'remaining_at_stop': held['remaining'],
            'pinned': pinned['code'], 'blocked_reset': reset['code']}


def resume_near_full(walk):
    walk.call('trim', body={'start': 2, 'count': 2})
    walk.call('reset', body={'zone': 1})
    run = walk.retire(0, 2)
    told = walk.read(0, 2)['blocks']
    tail = walk.layout()['zones'][0]
    ensure(run['resumed'] and run['moved'] == 2 and run['completed'], run)
    ensure([block['hex'] for block in told] == ['01020304', '05060708'], told)
    ensure(tail['phase'] == 'empty' and tail['generation'] == 1 and tail['tail'] == 2, tail)
    return {'resumed': run['resumed'], 'completed': run['completed'], 'generation': tail['generation'],
            'reused_tail': tail['tail']}


retire_near_full.after_restart = resume_near_full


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


WALKS = {'provision': provision, 'append': append, 'read': read, 'trim': trim, 'close': close,
         'finish': finish, 'reset': reset, 'clean-plan': clean_plan, 'clean-commit': clean_commit,
         'layout': layout, 'account': account, 'journal': journal,
         'retire-start': retire_start, 'retire-pause': retire_pause,
         'retire-near-full': retire_near_full}


def run(name):
    with TemporaryDirectory(prefix='windstep-walk-') as temp:
        state_path = Path(temp) / 'media.sqlite3'
        with serve(state_path) as url:
            walk = Walk(url)
            if name != 'provision':
                walk.provision()
            evidence = WALKS[name](walk)
            if getattr(WALKS[name], 'after_restart', None):
                resume = Walk(walk.url[:walk.url.rindex('/api')], walk.device)
            previous = walk.layout()
            identity = walk.device
        with serve(state_path) as url:
            reopened = Walk(url, identity).layout()
            ensure(reopened == previous, reopened)
            resumed = WALKS[name].after_restart(Walk(url, identity)) if getattr(WALKS[name], 'after_restart', None) else None
        observed = evidence if resumed is None else {**evidence, 'resumed': resumed}
        print(json.dumps({'workflow': name, 'reopened': True, 'observed': observed}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description='通过临时介质走查风阶工作流')
    parser.add_argument('workflow', nargs='?', choices=WALKS)
    args = parser.parse_args()
    for name in [args.workflow] if args.workflow else WALKS:
        run(name)


if __name__ == '__main__':
    main()

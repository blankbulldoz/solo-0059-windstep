#!/usr/bin/env python3
"""风阶巡检分页续查 · 端到端演示与核验。

用真实 HTTP 服务与 SQLite 介质（与 examples.media_walk 同一套现有设备栈）演示：

1. 单区物理明细分页（zone-page）与巡检单（inspections）；
2. 跨页覆盖：一笔覆盖写入的旧引用跨 P0/P1，新落点跨 P2/P3，
   重开冻结页可见“仅丢引用”；
3. 同址重用：保护式复位后在同一物理槽写入新一代，重开同一页可见
   “复位并同址写入新一代”，而快照字节与引用仍是当时的证据；
4. 服务重启后巡检单与页快照仍在，复核结论不变；
5. 多值班员同区、多区并行巡检；实际触发保留上限（max_pages=8），
   回收最旧页并留痕，核验承诺范围台账与受影响页；
6. 短 TTL 服务下巡检过期后快照回收，实时分页与新巡检可立即开始。

运行：python3 -m examples.inspection_walk
     python3 examples/inspection_walk.py
"""

import argparse
import json
import sys
import time
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from windstep.protocol import PREFIX  # noqa: E402
from windstep.retention import RetentionPolicy  # noqa: E402
from windstep.server import make_server  # noqa: E402

# 4 区 · 每区跨度 8 · 容量 8（槽 6、7 为几何空档）· 每块 4 字节。
# 每页 2 槽时每区 4 页，便于把一次覆盖的影响铺到多个页。
GEOMETRY = {'zones': 4, 'span': 8, 'capacity': 8, 'block_bytes': 4,
            'logical_blocks': 128, 'open_limit': 1, 'active_limit': 4}
PAGE_SIZE = 2


def ensure(condition, evidence):
    if not condition:
        raise AssertionError(json.dumps(evidence, ensure_ascii=False))


class Client:
    def __init__(self, base):
        self.base = base.rstrip('/')

    def call(self, method, path, query=None, body=None, status=200):
        url = self.base + path
        if query:
            url += '?' + urlencode(query)
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8')
        request = Request(url, data=data, method=method,
                          headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            raw = response.read()
            result = json.loads(raw.decode('utf-8')) if raw else {}
        ensure(response.status == status,
               {'expected': status, 'actual': response.status, 'path': path, 'result': result})
        return result

    def get(self, path, **kwargs):
        return self.call('GET', path, **kwargs)

    def post(self, path, body=None, **kwargs):
        return self.call('POST', path, body=body if body is not None else {}, **kwargs)

    def device_path(self, device_id, *tail):
        return f'/devices/{device_id}/' + '/'.join(str(part) for part in tail)


@contextmanager
def serve(state_path, policy):
    server = make_server(state_path, 0, policy)
    worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
    worker.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}{PREFIX}'
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


def start_inspection(client, device_id, **body):
    return client.post(client.device_path(device_id, 'inspections'), body, status=201)


def phase_print(phase, evidence):
    print(json.dumps({'phase': phase, 'ok': True, 'evidence': evidence},
                     ensure_ascii=False), flush=True)


def run_demo(state_path):
    evidence = {}

    # ── 阶段 1：建现有设备并布置跨页场景 ──────────────────────────────
    policy_long = RetentionPolicy(max_pages=8, ttl_seconds=3600)
    with serve(state_path, policy_long) as base:
        c = Client(base)
        device = c.post('/devices', {'name': '巡检续查演示介质', 'geometry': GEOMETRY}, status=201)
        did = device['id']
        evidence['device'] = {'id': did, 'geometry': GEOMETRY}

        # 逻辑 0..4 顺序落在 0 区第 0..4 槽（每笔单块、指定 0 区，位置确定）。
        seed = [('0', '11111111'), ('1', '22222222'), ('2', '33333333'),
                ('3', '44444444'), ('4', '55555555')]
        for start, hex_value in seed:
            c.post(c.device_path(did, 'append'),
                   {'start': int(start), 'hex': hex_value, 'zone': 0})

        live_p0 = c.get(c.device_path(did, 'zone-page'),
                        query={'zone': 0, 'page': 0, 'size': PAGE_SIZE})
        ensure(live_p0['page_count'] == 4, live_p0)
        ensure([(b['slot'], b['bytes'], b['ref']) for b in live_p0['blocks']]
               == [(0, '11111111', 0), (1, '22222222', 1)], live_p0)
        live_p2 = c.get(c.device_path(did, 'zone-page'),
                        query={'zone': 0, 'page': 2, 'size': PAGE_SIZE})
        ensure([(b['slot'], b['bytes'], b['ref']) for b in live_p2['blocks']]
               == [(4, '55555555', 4), (5, None, None)], live_p2)
        phase_print('1-seed-and-paged-live',
                    {'zone0_pages': live_p0['page_count'],
                     'live_p0': [{'slot': b['slot'], 'bytes': b['bytes'], 'ref': b['ref']}
                                 for b in live_p0['blocks']]})

        # ── 阶段 2：甲班开巡检，逐页冻结 P0/P1/P2 ─────────────────────
        inspection_a = start_inspection(c, did, viewer='alice', title='白班-甲',
                                        zone=0, page_size=PAGE_SIZE)
        aid = inspection_a['inspection']['id']
        captured = {}
        for index in (0, 1, 2):
            recorded = c.post(c.device_path(did, 'inspections', aid, 'page'),
                              {'index': index})
            page = recorded['page']
            ensure(page['integrity'] == 'intact', page)
            expected_summary = {'unchanged': 2} if index in (0, 1) else {'unchanged': 1, 'empty': 1}
            ensure(page['summary'] == expected_summary, page['summary'])
            captured[index] = page['slots']
        evidence['inspection_a'] = {'id': aid, 'viewer': 'alice', 'pages': [0, 1, 2],
                                    'snapshot_p0_slot1_bytes': captured[0][1]['snapshot']['bytes']}
        phase_print('2-inspection-captured', evidence['inspection_a'])

        # ── 阶段 3：跨页覆盖 ───────────────────────────────────────────
        # 一笔 3 块覆盖逻辑 1/2/3：旧引用在 P0 槽1 与 P1 槽2/3；
        # 追加落点为开放的 0 区槽 5/6/7，跨 P2（槽4-5）与 P3（槽6-7）。
        overwrite = c.post(c.device_path(did, 'append'),
                          {'start': 1, 'hex': 'aaaaaaaa' + 'bbbbbbbb' + 'cccccccc'})
        spots = [(b['logical'], b['zone'], b['generation'], b['slot'], b['physical'])
                 for b in overwrite['blocks']]
        ensure(spots == [(1, 0, 0, 5, 5), (2, 0, 0, 6, 6), (3, 0, 0, 7, 7)], spots)
        ensure(c.get(c.device_path(did, 'layout'))['zones'][0]['phase'] == 'finished',
               '0 区写满应自动结束')

        review_p0 = c.get(c.device_path(did, 'inspections', aid, 'page'),
                          query={'index': 0})['page']
        review_p1 = c.get(c.device_path(did, 'inspections', aid, 'page'),
                          query={'index': 1})['page']
        review_p2 = c.get(c.device_path(did, 'inspections', aid, 'page'),
                          query={'index': 2})['page']
        ensure(review_p0['summary'] == {'unchanged': 1, 'reference_lost': 1}, review_p0['summary'])
        ensure(review_p1['summary'] == {'reference_lost': 2}, review_p1['summary'])
        ensure(review_p2['summary'] == {'unchanged': 1, 'appended_same_generation': 1},
               review_p2['summary'])
        slot1_p0 = review_p0['slots'][1]
        ensure(slot1_p0['verdict'] == 'reference_lost'
               and slot1_p0['snapshot']['bytes'] == '22222222'
               and slot1_p0['current']['bytes'] == '22222222'
               and slot1_p0['current']['ref'] is None, slot1_p0)
        evidence['cross_page_overwrite'] = {
            'new_spots': spots,
            'p0_verdicts': [s['verdict'] for s in review_p0['slots']],
            'p1_verdicts': [s['verdict'] for s in review_p1['slots']],
            'p2_verdicts': [s['verdict'] for s in review_p2['slots']],
            'frozen_bytes_still_22222222': slot1_p0['snapshot']['bytes'],
        }
        phase_print('3-cross-page-overwrite-reference-lost', evidence['cross_page_overwrite'])

        # ── 阶段 4：保护式复位 + 同址写入新一代 ───────────────────────
        denied_reset = c.post(c.device_path(did, 'reset'), {'zone': 0}, status=409)
        ensure(denied_reset['code'] == 'live_data', denied_reset)
        released = c.post(c.device_path(did, 'trim'), {'start': 0, 'count': 5})
        ensure(released['released'] == [0, 1, 2, 3, 4], released)
        reset_result = c.post(c.device_path(did, 'reset'), {'zone': 0})
        ensure(reset_result['generation'] == 1, reset_result)
        reuse_0 = c.post(c.device_path(did, 'append'),
                         {'start': 0, 'hex': 'd0d0d0d0', 'zone': 0})
        reuse_12 = c.post(c.device_path(did, 'append'),
                          {'start': 2, 'hex': 'e1e1e1e1' + 'e2e2e2e2', 'zone': 0})
        reuse_4 = c.post(c.device_path(did, 'append'),
                         {'start': 4, 'hex': 'f4f4f4f4', 'zone': 0})
        reuse_spots = [(b['logical'], b['generation'], b['slot'], b['physical'])
                       for b in [*reuse_0['blocks'], *reuse_12['blocks'], *reuse_4['blocks']]]
        ensure(reuse_spots == [(0, 1, 0, 0), (2, 1, 1, 1), (3, 1, 2, 2), (4, 1, 3, 3)],
               reuse_spots)

        reused_p0 = c.get(c.device_path(did, 'inspections', aid, 'page'),
                          query={'index': 0})['page']
        reused_p1 = c.get(c.device_path(did, 'inspections', aid, 'page'),
                          query={'index': 1})['page']
        reused_p2 = c.get(c.device_path(did, 'inspections', aid, 'page'),
                          query={'index': 2})['page']
        ensure(reused_p0['summary'] == {'reused_new_generation': 2}, reused_p0['summary'])
        ensure(reused_p1['summary'] == {'reused_new_generation': 2}, reused_p1['summary'])
        ensure(reused_p2['summary'] == {'reset_empty': 2}, reused_p2['summary'])
        same_addr = reused_p0['slots'][1]
        ensure(same_addr['slot'] == 1 and same_addr['physical'] == 1
               and same_addr['snapshot']['generation'] == 0
               and same_addr['snapshot']['bytes'] == '22222222'
               and same_addr['snapshot']['ref'] == 1
               and same_addr['current']['generation'] == 1
               and same_addr['current']['bytes'] == 'e1e1e1e1'
               and same_addr['current']['ref'] == 2, same_addr)
        ensure(reused_p0['integrity'] == 'intact'
               and reused_p0['captured_generation'] == 0, reused_p0)
        evidence['same_address_reuse'] = {
            'reset_generation': reset_result['generation'],
            'reuse_spots': reuse_spots,
            'p0_verdicts': [s['verdict'] for s in reused_p0['slots']],
            'p1_verdicts': [s['verdict'] for s in reused_p1['slots']],
            'p2_verdicts': [s['verdict'] for s in reused_p2['slots']],
            'slot1_snapshot': same_addr['snapshot'],
            'slot1_current': same_addr['current'],
        }
        phase_print('4-reset-and-same-address-new-generation', evidence['same_address_reuse'])

    # ── 阶段 5：服务重启后复核（同一状态文件、同一保留策略） ───────────
    with serve(state_path, policy_long) as base:
        c = Client(base)
        reopened_list = c.get(c.device_path(did, 'inspections'))
        ensure([item['id'] for item in reopened_list['inspections']] == [aid],
               reopened_list)
        restart_p0 = c.get(c.device_path(did, 'inspections', aid, 'page'),
                           query={'index': 0})['page']
        restart_p1 = c.get(c.device_path(did, 'inspections', aid, 'page'),
                           query={'index': 1})['page']
        ensure(restart_p0['integrity'] == 'intact'
               and restart_p0['summary'] == {'reused_new_generation': 2}, restart_p0)
        ensure(restart_p1['summary'] == {'reused_new_generation': 2}, restart_p1)
        ensure(restart_p0['slots'][0]['snapshot']['bytes'] == '11111111', restart_p0)
        evidence['restart_review'] = {'server_restarted': True,
                                      'inspection_still_open': aid,
                                      'p0_after_restart': restart_p0['summary'],
                                      'snapshot_bytes_preserved': True}
        phase_print('5-restart-review', evidence['restart_review'])

        # ── 阶段 6：多人同区 + 多区并行巡检，触发保留上限 ──────────────
        b = start_inspection(c, did, viewer='bob', title='夜班-乙',
                             zone=0, page_size=PAGE_SIZE)
        bid = b['inspection']['id']
        for index in range(4):  # 0 区每页 2 槽、容量 8 → 4 页
            c.post(c.device_path(did, 'inspections', bid, 'page'), {'index': index})

        carol = start_inspection(c, did, viewer='carol', title='大区巡检-丙',
                                 zone=1, page_size=4)
        cid = carol['inspection']['id']
        c.post(c.device_path(did, 'inspections', cid, 'page'), {'index': 0})  # 1 区 P0

        dave = start_inspection(c, did, viewer='dave', title='大区巡检-丁',
                               zone=2, page_size=4)
        did_ins = dave['inspection']['id']
        # 接纳 D 的首页时总数 9 > 上限 8 → 回收最旧的未置顶页 A/P0。
        d_rec = c.post(c.device_path(did, 'inspections', did_ins, 'page'), {'index': 0})
        reclaimed = d_rec['reclaimed']
        ensure(len(reclaimed) == 1 and reclaimed[0]['inspection'] == aid
               and reclaimed[0]['page_index'] == 0
               and reclaimed[0]['reason'] == 'cap', reclaimed)
        evidence['cap_trigger'] = {'limit': 8, 'new_inspection': did_ins,
                                   'reclaimed_pages': reclaimed}

        retention = c.get(c.device_path(did, 'inspections', 'retention'))
        ensure(retention['total_pages'] == 8 and retention['limit_pages'] == 8, retention)
        ledger = {item['id']: item for item in retention['committed']}
        ensure(sorted(p['page_index'] for p in ledger[aid]['pages']) == [1, 2], ledger[aid])
        ensure(sorted(p['page_index'] for p in ledger[bid]['pages']) == [0, 1, 2, 3], ledger[bid])
        ensure([p['page_index'] for p in ledger[cid]['pages']] == [0], ledger[cid])
        ensure([p['page_index'] for p in ledger[did_ins]['pages']] == [0], ledger[did_ins])
        cap_events = [e for e in retention['events'] if e['reason'] == 'cap']
        ensure(len(cap_events) == 1, retention['events'])
        affected = cap_events[0]
        affected_snapshot = affected['detail']['snapshot']
        ensure(affected['inspection'] == aid and affected['page_index'] == 0
               and affected['viewer'] == 'alice'
               and [s['bytes'] for s in affected_snapshot] == ['11111111', '22222222'],
               affected)
        # 受影响页重开得到明确的 410 回收说明；未受影响页仍可复核。
        gone = c.get(c.device_path(did, 'inspections', aid, 'page'),
                     query={'index': 0}, status=410)
        ensure(gone['code'] == 'page_reclaimed', gone)
        survivors = c.get(c.device_path(did, 'inspections', aid, 'page'),
                          query={'index': 1})['page']
        ensure(survivors['integrity'] == 'intact' and survivors['summary'], survivors)
        alice_only = c.get(c.device_path(did, 'inspections'), query={'viewer': 'alice'})
        ensure([item['id'] for item in alice_only['inspections']] == [aid]
               and alice_only['inspections'][0]['page_count'] == 2, alice_only)
        # 置顶承诺：B 置顶后标志随列表返回（置顶页不参与上限回收）。
        pinned = c.post(c.device_path(did, 'inspections', bid, 'pin'), {'pinned': True})
        ensure(pinned['inspection']['pinned'] is True, pinned)
        c.post(c.device_path(did, 'inspections', bid, 'pin'), {'pinned': False})
        evidence['retention_ledger'] = {
            'total_pages': retention['total_pages'],
            'committed': {viewer: sorted(p['page_index'] for p in item['pages'])
                          for viewer, item in
                          ((item['viewer'], item) for item in retention['committed'])},
            'affected_page_event': {'inspection': affected['inspection'],
                                    'viewer': affected['viewer'],
                                    'page_index': affected['page_index'],
                                    'slots': [s['slot'] for s in affected_snapshot],
                                    'frozen_bytes': [s['bytes'] for s in affected_snapshot]},
            'reopen_evicted_status': gone['code'],
        }
        phase_print('6-retention-limit-triggered-and-pages-checked', evidence['retention_ledger'])

        # 并行查看：多个线程同时拉取台账与不同巡检页，全部成功。
        def parallel_read(task):
            kind, value = task
            if kind == 'ledger':
                return c.get(c.device_path(did, 'inspections', 'retention'))['total_pages']
            if kind == 'b-page':
                return c.get(c.device_path(did, 'inspections', bid, 'page'),
                             query={'index': value})['page']['integrity']
            if kind == 'alice':
                return c.get(c.device_path(did, 'inspections'),
                             query={'viewer': 'alice'})['retention']['total_pages']
            raise ValueError(kind)

        tasks = [('ledger', None)] * 3 + [('b-page', i) for i in range(4)] + [('alice', None)] * 2
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(parallel_read, tasks))
        ensure(all(result in (8, 'intact') for result in results), results)
        phase_print('7-parallel-viewers', {'concurrent_requests': len(tasks), 'all_ok': True})

    # ── 阶段 7：短 TTL 重启 → 巡检过期 → 新的实时查看 ─────────────────
    policy_ttl = RetentionPolicy(max_pages=64, ttl_seconds=2)
    with serve(state_path, policy_ttl) as base:
        c = Client(base)
        erin = start_inspection(c, did, viewer='erin', title='过期演示-戊',
                               zone=3, page_size=2)
        eid = erin['inspection']['id']
        e_rec = c.post(c.device_path(did, 'inspections', eid, 'page'), {'index': 0})
        ensure(e_rec['page']['summary'] == {'empty': 2}, e_rec['page']['summary'])
        phase_print('8-expiry-wait', {'inspection': eid, 'ttl_seconds': 2, 'wait': 2.3})
        time.sleep(2.3)

        expired_session = c.get(c.device_path(did, 'inspections', eid), status=410)
        ensure(expired_session['code'] == 'inspection_expired', expired_session)
        expired_page = c.get(c.device_path(did, 'inspections', eid, 'page'),
                             query={'index': 0}, status=410)
        ensure(expired_page['code'] == 'inspection_expired', expired_page)
        retention_after = c.get(c.device_path(did, 'inspections', 'retention'))
        ensure(retention_after['total_pages'] == 8, retention_after['total_pages'])
        ttl_events = [e for e in retention_after['events']
                     if e['reason'] == 'ttl' and e['inspection'] == eid]
        ensure(len(ttl_events) == 1 and ttl_events[0]['page_index'] == 0, ttl_events)

        # 巡检过期不影响实时分页：0 区当前仍是第 1 代同址复用后的布局。
        live_after = c.get(c.device_path(did, 'zone-page'),
                           query={'zone': 0, 'page': 0, 'size': 2})
        ensure(live_after['blocks'][0]['generation'] == 1
               and live_after['blocks'][0]['bytes'] == 'd0d0d0d0', live_after)

        # 过期后立即开始新巡检并冻结新页。
        frank = start_inspection(c, did, viewer='frank', title='过期后新实时查看',
                                zone=0, page_size=2)
        fid = frank['inspection']['id']
        f_rec = c.post(c.device_path(did, 'inspections', fid, 'page'), {'index': 0})
        ensure(f_rec['created'] is True and f_rec['page']['integrity'] == 'intact', f_rec)
        ensure(f_rec['page']['slots'][0]['current']['bytes'] == 'd0d0d0d0'
               and f_rec['page']['slots'][0]['verdict'] == 'unchanged', f_rec['page'])
        f_review = c.get(c.device_path(did, 'inspections', fid, 'page'),
                         query={'index': 0})
        ensure(f_review['page']['slots'][1]['current']['bytes'] == 'e1e1e1e1', f_review)
        evidence['expiry_and_new_live'] = {
            'expired_inspection': eid,
            'expired_code': 'inspection_expired',
            'ttl_reclamation_event': {'reason': 'ttl', 'page_index': 0},
            'pages_after_expiry': retention_after['total_pages'],
            'live_zone0_p0_slot0': live_after['blocks'][0],
            'new_inspection': fid,
            'new_page_verdict': f_rec['page']['summary'],
        }
        phase_print('9-expired-then-new-live-view', evidence['expiry_and_new_live'])

    return evidence


def main():
    parser = argparse.ArgumentParser(description='风阶巡检分页续查演示')
    parser.add_argument('--state', type=Path, default=None,
                        help='复用指定介质文件（默认独立临时目录）')
    args = parser.parse_args()
    if args.state is not None:
        args.state.parent.mkdir(parents=True, exist_ok=True)
        state_path = args.state
        run_demo(state_path)
    else:
        with TemporaryDirectory(prefix='windstep-inspection-') as temp:
            state_path = Path(temp) / 'inspection-demo.sqlite3'
            run_demo(state_path)
    print(json.dumps({'workflow': 'inspection-demo', 'all_checks_passed': True},
                     ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()

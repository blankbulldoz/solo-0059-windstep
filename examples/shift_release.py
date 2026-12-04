"""交班条件释放走查：读时凭据 -> 三种变化穿插 -> 条件释放 -> 按冲突段重读再处理。

用独立临时介质启动真实 HTTP 服务，并在场景中途重启一次服务，验证读时
凭据与冲突判定状态跨重启可用。运行：

    python3 -m examples.shift_release

脚本全部断言通过后打印一行 JSON 证据；任何断言失败以非零码退出。
"""

import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.media_walk import Walk, ensure, serve

GEOMETRY = {'zones': 6, 'span': 8, 'capacity': 6, 'block_bytes': 4,
            'logical_blocks': 128, 'open_limit': 1, 'active_limit': 3}

BATCH_VALUES = [0xA0 + i for i in range(8)]


def block(value):
    return f'{value & 0xFF:02x}' * 4


BATCH_HEX = ''.join(block(value) for value in BATCH_VALUES)
BATCH_BYTES = [block(value) for value in BATCH_VALUES]


def phase_one(walk):
    """读批次、签发凭据，然后把三种易误判变化穿插在同一次条件释放之前。"""
    device = walk.provision(name='交班介质', geometry=GEOMETRY)
    walk.write(0, BATCH_HEX)  # 逻辑 0..7 落数据；8..11 本就是空洞

    before = walk.read(0, 1)['blocks'][0]['location']

    issued = walk.call('read-credential',
                       body={'start': 0, 'count': 12, 'ttl': 7200}, status=200)
    credential = issued['credential']
    ensure(credential['id'] and credential['count'] == 12
           and credential['ttl_seconds'] == 7200
           and 7198 <= credential['remaining_seconds'] <= 7200, credential)
    ensure([item['hex'] for item in issued['blocks']] == BATCH_BYTES + [None] * 4,
           issued['blocks'])
    five_read_location = issued['blocks'][5]['location']

    # 变化一：整理 0 区。逻辑 0..5 只换物理位置与区代次，字节不变。
    plan = walk.call('plan', query='?zone=0')
    ensure(plan['eligible'] and plan['zone'] == 0 and plan['live'] == 6, plan)
    cleaned = walk.call('clean', body={'zone': 0, 'token': plan['token']})
    ensure(cleaned['moved'] == 6 and cleaned['generation'] == 1, cleaned)
    moved_read = walk.read(0, 6)['blocks']
    ensure([item['hex'] for item in moved_read] == BATCH_BYTES[:6], moved_read)
    after = moved_read[0]['location']
    ensure(after['physical'] != before['physical']
           or after['zone'] != before['zone'], (before, after))

    # 变化二：相邻两址——5 号覆写写回完全相同的字节；6 号覆写为不同字节。
    same_bytes = BATCH_BYTES[5]          # a5a5a5a5，读时与写后一致
    changed_bytes = 'ee112233'
    walk.write(5, same_bytes + changed_bytes)
    reread_five = walk.read(5, 1)['blocks'][0]
    ensure(reread_five['hex'] == same_bytes, reread_five)
    ensure((reread_five['location']['zone'], reread_five['location']['slot'])
           != (five_read_location['zone'], five_read_location['slot']),
           (five_read_location, reread_five['location']))

    # 变化三：8、9 号读时是空洞，写入后又释放，终态重新变回空洞。
    walk.write(8, 'c8c8c8c8' + 'c9c9c9c9')
    written_holes = walk.read(8, 2)['blocks']
    ensure([item['hex'] for item in written_holes] == ['c8c8c8c8', 'c9c9c9c9'], written_holes)
    cycle = walk.call('trim', body={'start': 8, 'count': 2})
    ensure(cycle['released'] == [8, 9], cycle)
    back_to_holes = walk.read(8, 2)['blocks']
    ensure([item['hex'] for item in back_to_holes] == [None, None], back_to_holes)

    return {'device': walk.device, 'credential_id': credential['id'],
            'read_location_before_clean': before,
            'read_location_after_clean': after,
            'clean_moved': cleaned['moved']}


def phase_two(walk, handoff):
    """重启后的交班：凭据仍有效，条件释放、按段重读再处理、过期与计量核对。"""
    state = walk.call('release-state')
    cred = next(item for item in state['credentials'] if item['id'] == handoff['credential_id'])
    ensure(cred['expired'] is False and cred['remaining_seconds'] > 7000, cred)
    ensure(state['state']['tracked_addresses'] >= 12, state['state'])

    # 同一次条件释放：跨重启使用读时凭据。
    result = walk.call('conditional-release',
                       body={'credential': handoff['credential_id']}, status=200)
    summary = result['summary']
    ensure(summary == {'addresses': 12, 'clean': 8, 'released': 6,
                       'conflict_addresses': 4, 'conflict_segments': 2}, summary)
    ensure(result['released'] == [0, 1, 2, 3, 4, 7], result['released'])
    segments = result['conflict_segments']
    ensure([(s['start'], s['count'], s['addresses']) for s in segments]
           == [(5, 2, [5, 6]), (8, 2, [8, 9])], segments)
    reasons = {address: segment['reasons'][str(address)]
               for segment in segments for address in segment['addresses']}
    ensure('rewrite_same_bytes' in reasons[5], reasons)
    ensure('content_changed' in reasons[6], reasons)
    ensure(reasons[8] == ['hole_cycle'] and reasons[9] == ['hole_cycle'], reasons)
    ensure(result['credential']['evaluations'] == 1
           and result['credential']['last_used_at'] is not None, result['credential'])
    released_revision = result['revision']

    # 按返回的冲突段重读，再用老的普通释放逐段处理。
    segment_one = walk.read(5, 2)['blocks']
    ensure([b['hex'] for b in segment_one] == ['a5a5a5a5', 'ee112233'], segment_one)
    segment_two = walk.read(8, 2)['blocks']
    ensure([b['hex'] for b in segment_two] == [None, None], segment_two)
    retrim_one = walk.call('trim', body={'start': 5, 'count': 2})
    ensure(retrim_one['released'] == [5, 6] and retrim_one['revision'] > released_revision, retrim_one)
    retrim_two = walk.call('trim', body={'start': 8, 'count': 2})
    ensure(retrim_two['released'] == [] and retrim_two['revision'] == retrim_one['revision'], retrim_two)
    final_range = walk.read(0, 12)['blocks']
    ensure(all(block['hex'] is None for block in final_range), final_range)

    # 核对老调用方的普通释放行为：形状、修订推进、空洞空释放与拒绝路径不变。
    walk.write(20, 'd0d1d2d3')
    ensure(walk.read(20, 1)['blocks'][0]['hex'] == 'd0d1d2d3', 'old-caller read')
    old_trim = walk.call('trim', body={'start': 20, 'count': 1})
    ensure(old_trim['released'] == [20] and 'revision' in old_trim and 'seq' in old_trim, old_trim)
    old_trim_again = walk.call('trim', body={'start': 20, 'count': 1})
    ensure(old_trim_again['released'] == [] and old_trim_again['revision'] == old_trim['revision'],
           old_trim_again)
    unknown_field = walk.call('trim', body={'start': 20, 'count': 1, 'extra': 1}, status=400)
    ensure(unknown_field['code'] == 'argument', unknown_field)
    bad_count = walk.call('trim', body={'start': 0, 'count': 0}, status=400)
    ensure(bad_count['code'] == 'argument', bad_count)
    plain_read = walk.read(20, 1)
    ensure(plain_read['blocks'][0]['hex'] is None, plain_read)

    # 凭据过期：短有效期凭据到期后条件释放必须被拒绝，状态接口显示过期。
    short = walk.call('read-credential', body={'start': 60, 'count': 2, 'ttl': 1})['credential']
    ensure(short['remaining_seconds'] == 1, short)
    time.sleep(1.2)
    state = walk.call('release-state')
    short_view = next(item for item in state['credentials'] if item['id'] == short['id'])
    ensure(short_view['expired'] is True and short_view['remaining_seconds'] == 0, short_view)
    expired = walk.call('conditional-release', body={'credential': short['id']}, status=409)
    ensure(expired['code'] == 'credential_expired', expired)
    missing = walk.call('conditional-release',
                        body={'credential': '0' * 32}, status=404)
    ensure(missing['code'] == 'credential_missing', missing)
    bad_id = walk.call('conditional-release', body={'credential': 'not-a-credential'}, status=400)
    ensure(bad_id['code'] == 'argument', bad_id)
    no_id = walk.call('conditional-release', body={}, status=400)
    ensure(no_id['code'] == 'argument', no_id)

    # 两种负载的判定状态计量：少数热点反复改 + 大量地址只碰一次。
    for k in range(6):
        walk.write(30, block(0x40 + k))
    walk.write(40, ''.join(block(0x70 + i) for i in range(16)))
    state = walk.call('release-state')
    guard = state['state']
    ensure(guard['tracked_addresses'] == 32, guard)
    ensure(guard['event_records'] == 40, guard)
    ensure(guard['write_events'] == 35 and guard['release_events'] == 5, guard)
    workloads = {item['class']: item for item in guard['workloads']}
    ensure(workloads['hotspot']['addresses'] == 6
           and workloads['hotspot']['event_records'] == 18, workloads)
    ensure(workloads['single_touch']['addresses'] == 22
           and workloads['single_touch']['event_records'] == 22, workloads)
    ensure(workloads['untouched']['addresses'] == 4, workloads)
    top = guard['hot_addresses'][0]
    ensure(top['logical'] == 30 and top['event_count'] == 6, guard['hot_addresses'])
    ensure(guard['credentials']['rows'] == 2
           and guard['credentials']['snapshot_entries'] == 14, guard['credentials'])

    return {
        'conditional_summary': summary,
        'released_clean': result['released'],
        'conflict_segments': [(s['start'], s['count']) for s in segments],
        'conflict_reasons': reasons,
        'credential_after_restart': {'id': cred['id'], 'evaluations': cred['evaluations'] + 1},
        'expiry_demo': {'ttl': 1, 'rejected_code': expired['code']},
        'workload_state': guard,
        'old_trim': {'first_released': old_trim['released'],
                     'repeat_released': old_trim_again['released'],
                     'revision_unchanged': old_trim_again['revision'] == old_trim['revision']},
    }


def run():
    with TemporaryDirectory(prefix='windstep-handover-') as temp:
        state_path = Path(temp) / 'handover.sqlite3'
        with serve(state_path) as url:
            walk = Walk(url)
            handoff = phase_one(walk)
        # 模拟一次重启：同一介质文件、新服务进程（这里是新服务实例）继续。
        with serve(state_path) as url:
            reopened = Walk(url, handoff['device'])
            evidence = phase_two(reopened, handoff)
        print(json.dumps({'workflow': 'shift-release', 'restarted': True,
                          'observed': evidence}, ensure_ascii=False, indent=2))


def main():
    run()


if __name__ == '__main__':
    main()

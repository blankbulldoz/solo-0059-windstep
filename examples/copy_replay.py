"""风阶故障回放：成批逻辑范围复制的端到端走查。

场景对应故障回放的真实操作链：

1. 在同一台设备上准备来源：仓内示例的 ``a1a2a3a4`` + 真实全零块
   ``00000000``（零尾部），中间留一个空洞，末尾再放一个数据块；
2. 把盘面 24 个物理槽全部写满（所有区已结束、可追加槽为 0），
   仍把同一来源成批复制成 30 份——复制只共享物理块，不申请新槽；
3. 复制时来源中的空洞清掉目的段原有映射（先埋好两个“受害者”块和
   一批填满盘面的块），真实全零块经共享仍读回原字节；
4. 另起一台设备重现交叉覆盖：目的段与来源段重叠，整批按开始时
   快照读取，验证不会发生批内级联；目的段彼此重叠的请求被拒绝；
5. 关闭服务并以同一介质文件重启，核对布局完全一致；
6. 重启后先复位只剩陈旧块的 1 区，腾出可写入区；覆写第一个副本
   （写时复制，不影响来源和其余副本）；预览并提交 0 区整理：
   3 个被 92 个地址引用的物理块只实际写 3 次，全部引用改指新落点；
7. 核对原件、其余副本的读回字节、区图引用列表与全局物理实占，
   再演示副本释放与原件覆写/释放的独立性，以及命令日志回执。

运行：

    python3 -m examples.copy_replay
"""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from examples.media_walk import Walk, ensure, serve  # noqa: E402

COPY_GEOMETRY = {'zones': 4, 'span': 8, 'capacity': 6, 'block_bytes': 4,
                 'logical_blocks': 256, 'open_limit': 1, 'active_limit': 2}
CROSS_GEOMETRY = {'zones': 4, 'span': 6, 'capacity': 4, 'block_bytes': 4,
                  'logical_blocks': 64, 'open_limit': 1, 'active_limit': 2}

# 来源逻辑范围 [0, 4)：数据块、仓内零尾部安排中的真实全零块、空洞、数据块。
SOURCE_PATTERN = ['a1a2a3a4', '00000000', None, 'c3c3c3c3']
# 30 个彼此不重叠的四块目的段，铺满逻辑 8..127。
GRID_STARTS = [8 + 4 * k for k in range(30)]


def read_hex(walk, start, count):
    return [block['hex'] for block in walk.read(start, count)['blocks']]


def read_physical(walk, start, count):
    return [block['location']['physical'] if block['location'] else None
            for block in walk.read(start, count)['blocks']]


def zone_slots(walk, zone):
    detail = walk.call('zone', query=f'?zone={zone}')
    slots = {}
    for block in detail['blocks']:
        slot = slots.setdefault(block['slot'], {
            'slot': block['slot'], 'physical': block['physical'], 'bytes': block['bytes'],
            'references': list(block['references']), 'ref_count': block['ref_count']})
    for entry in slots.values():
        entry['references'] = sorted(entry['references'])
    return detail['zone'], slots, detail


def seed_main(walk):
    first = walk.write(0, 'a1a2a3a400000000')
    ensure([block['physical'] for block in first['blocks']] == [0, 1], first)
    third = walk.write(3, 'c3c3c3c3')
    ensure(third['blocks'][0]['physical'] == 2, third)
    victim_one = walk.write(10, 'deadbeef')
    victim_two = walk.write(14, 'cafebabe')
    ensure(victim_one['blocks'][0]['physical'] == 3
           and victim_two['blocks'][0]['physical'] == 4,
           [victim_one, victim_two])
    # 用 19 个块填满剩余 19 个物理槽（5 个来源/受害者槽已占 0 区 0..4）。
    fill_hex = ''.join(f'{0x70000000 + index:08x}' for index in range(19))
    fill = walk.write(64, fill_hex)
    ensure(len(fill['blocks']) == 19, fill)
    layout = walk.layout()
    ensure(layout['totals']['tail'] == 0, layout['totals'])
    ensure([zone['phase'] for zone in layout['zones']] == ['finished'] * 4, layout['zones'])
    ensure([zone['pointer'] for zone in layout['zones']] == [6, 6, 6, 6], layout['zones'])
    return {'physical_slots': 24, 'tail_after_seed': layout['totals']['tail']}


def fanout_copy(walk):
    result = walk.call('copy', body={'start': 0, 'count': 4, 'destinations': GRID_STARTS})
    ensure(result['copies'] == 30, result)
    ensure(result['blocks'] == 120, result)
    ensure((result['linked'], result['same'], result['holes']) == (90, 0, 30), result)
    ensure(result['cleared'] == 7 and result['physical_grains'] == 3, result)
    by_dest = {item['dest']: item for item in result['items']}
    for dest in (8, 12, 64, 68, 72, 76, 80):
        ensure(by_dest[dest]['cleared'] == 1 and by_dest[dest]['holes'] == 1, by_dest[dest])
    ensure(by_dest[8]['shared'] == 3, by_dest[8])
    return {'copies': result['copies'], 'blocks': result['blocks'],
            'shared_dest_blocks': result['linked'], 'source_holes': result['holes'],
            'cleared_dest_blocks': result['cleared'], 'shared_physical_grains': result['physical_grains']}


def verify_fanout_reads(walk):
    ensure(read_hex(walk, 0, 4) == SOURCE_PATTERN, '原件被批处理改动')
    for dest in GRID_STARTS:
        got = read_hex(walk, dest, 4)
        ensure(got == SOURCE_PATTERN, {'dest': dest, 'got': got})
    # 多份副本与原件落在同一物理块上；空洞位置没有落点。
    ensure(read_physical(walk, 8, 4) == [0, 1, None, 2], read_physical(walk, 8, 4))
    ensure(read_physical(walk, 12, 4) == [0, 1, None, 2], read_physical(walk, 12, 4))
    ensure(read_hex(walk, 10, 1) == [None], '被空洞复制清掉的受害者一仍应是空洞')
    ensure(read_hex(walk, 14, 1) == [None], '被空洞复制清掉的受害者二仍应是空洞')
    zone0, slots, _ = zone_slots(walk, 0)
    ensure(slots[3]['bytes'] == 'deadbeef' and slots[3]['references'] == [], slots[3])
    ensure(slots[4]['bytes'] == 'cafebabe' and slots[4]['references'] == [], slots[4])
    expected_a = [0] + GRID_STARTS
    expected_z = [1] + [dest + 1 for dest in GRID_STARTS]
    expected_c = [3] + [dest + 3 for dest in GRID_STARTS]
    ensure(slots[0]['references'] == expected_a and slots[0]['ref_count'] == 31, slots[0])
    ensure(slots[1]['references'] == expected_z and slots[1]['ref_count'] == 31, slots[1])
    ensure(slots[2]['references'] == expected_c and slots[2]['ref_count'] == 31, slots[2])
    return {'grid_copies_verified': len(GRID_STARTS),
            'shared_refs_per_grain': [slots[0]['ref_count'], slots[1]['ref_count'], slots[2]['ref_count']],
            'stale_victim_slots': {3: slots[3]['bytes'], 4: slots[4]['bytes']}}


def verify_overlap_rejection(walk):
    before = walk.layout()['device']['revision']
    denied = walk.call('copy', body={'start': 0, 'count': 4, 'destinations': [8, 10]}, status=400)
    ensure(denied['code'] == 'overlap', denied)
    after = walk.layout()['device']['revision']
    ensure(after == before, {'before': before, 'after': after})
    ensure(read_hex(walk, 8, 4) == SOURCE_PATTERN, '被拒绝的重叠批不得改动介质')
    return {'rejected_code': denied['code'], 'revision_unchanged': before}


def verify_cross_cover(url):
    cross = Walk(url)
    cross.provision(name='交叉覆盖回放介质', geometry=CROSS_GEOMETRY)
    cross.write(0, 'a1a2a3a400000000')   # LBA0=数据，LBA1=真实全零块（零尾部）
    cross.write(2, 'b2b2b2b2')           # LBA2=数据
    result = cross.call('copy', body={'start': 0, 'count': 3, 'destinations': [1, 4]})
    ensure(result['copies'] == 2 and result['holes'] == 0 and result['linked'] == 6, result)
    got = read_hex(cross, 0, 7)
    # 目的段 [1,4) 交叉覆盖来源 [0,3)：LBA1/2/3 必须呈现批开始时的来源快照，
    # 而不是按应用顺序读到的中途结果（否则 LBA2 会被级联成 a1a2a3a4）。
    expected = ['a1a2a3a4', 'a1a2a3a4', '00000000', 'b2b2b2b2',
                'a1a2a3a4', '00000000', 'b2b2b2b2']
    ensure(got == expected, {'got': got, 'expected': expected})
    zero_block = cross.read(2, 1)['blocks'][0]
    ensure(zero_block['hex'] == '00000000' and zero_block['location']['physical'] == 1, zero_block)
    revision_before = cross.layout()['device']['revision']
    self_copy = cross.call('copy', body={'start': 0, 'count': 3, 'destinations': [0]})
    revision_after = cross.layout()['device']['revision']
    ensure(self_copy['same'] == 3 and self_copy['changed_blocks'] == 0, self_copy)
    ensure(revision_after == revision_before, {'before': revision_before, 'after': revision_after})
    ensure(read_hex(cross, 0, 7) == expected, '自复制幂等性被破坏')
    return {'read_0_7': got, 'zero_block_physical': zero_block['location']['physical'],
            'self_copy_revision_unchanged': revision_before}


def post_restart(walk):
    reopened_totals = walk.layout()['totals']
    ensure(reopened_totals['tail'] == 0, reopened_totals)

    # 重启后先腾出适合写入的区：1 区的 6 个物理块已全部失去引用（陈旧填充块），
    # 复位推进到第 1 代并清空槽位，得到 6 个可追加槽。
    reset = walk.call('reset', body={'zone': 1})
    ensure(reset['generation'] == 1, reset)
    layout = walk.layout()
    zone_one = layout['zones'][1]
    ensure(zone_one['phase'] == 'empty' and zone_one['generation'] == 1
           and zone_one['pointer'] == 0 and layout['totals']['tail'] == 6, layout['zones'][1])

    # 覆写第一个副本 LBA8：追加新 grain（1 区第 0 槽，物理 8），只改这一个地址。
    overwrite = walk.write(8, 'd0d0d0d0')
    spot = overwrite['blocks'][0]
    ensure((spot['zone'], spot['generation'], spot['slot'], spot['physical']) == (1, 1, 0, 8), spot)
    ensure(read_hex(walk, 8, 1) == ['d0d0d0d0'], '覆写副本读回不符')
    ensure(read_hex(walk, 12, 1) == ['a1a2a3a4'] and read_physical(walk, 12, 1) == [0],
           '覆写一个副本不应影响共享同一物理块的其余副本')
    tail_after_overwrite = walk.layout()['totals']['tail']
    ensure(tail_after_overwrite == 5, tail_after_overwrite)

    # 预览 0 区整理：3 个去重物理块，承载 92 个逻辑引用。
    plan = walk.call('plan', query='?zone=0')
    ensure(plan['eligible'], plan)
    ensure(plan['live'] == 3 and plan['references'] == 92,
           {'live': plan['live'], 'references': plan.get('references')})
    ensure([move['to']['physical'] for move in plan['moves']] == [9, 10, 11], plan['moves'])
    expected_a_refs = [0] + [8 + 4 * k for k in range(1, 30)]
    ensure(plan['moves'][0]['logicals'] == expected_a_refs, plan['moves'][0])
    ensure([move['references'] for move in plan['moves']] == [30, 31, 31], plan['moves'])
    ensure(plan['net_tail'] == 3, plan)

    applied = walk.call('clean', body={'zone': 0, 'token': plan['token']})
    ensure(applied['moved'] == 3 and applied['physical_written'] == 3, applied)
    ensure(applied['references'] == 92, applied)
    ensure([move['to']['physical'] for move in applied['moves']] == [9, 10, 11], applied)

    # 整理后字节与落点：原件三个共享块改指 1 区第 1..3 槽；空洞仍是空洞。
    ensure(read_hex(walk, 0, 4) == SOURCE_PATTERN, '整理后原件字节变化')
    ensure(read_physical(walk, 0, 4) == [9, 10, None, 11], read_physical(walk, 0, 4))
    for dest in GRID_STARTS:
        expected = ['d0d0d0d0', '00000000', None, 'c3c3c3c3'] if dest == 8 else SOURCE_PATTERN
        got = read_hex(walk, dest, 4)
        ensure(got == expected, {'dest': dest, 'got': got})
    ensure(read_physical(walk, 12, 4) == [9, 10, None, 11], read_physical(walk, 12, 4))

    after = walk.layout()
    totals = after['totals']
    ensure(totals['references'] == 93, totals)
    ensure((totals['live'], totals['stale'], totals['grains']) == (4, 12, 16), totals)
    ensure((totals['tail'], totals['gap']) == (8, 8), totals)
    ensure(totals['tail'] - tail_after_overwrite == applied['net_tail'], totals)

    # 区图核对：0 区已复位为空代；1 区四个物理块的引用清单与实占一致；2/3 区陈旧块保留。
    zone0, slots0, detail0 = zone_slots(walk, 0)
    ensure(zone0['generation'] == 1 and zone0['phase'] == 'empty' and detail0['blocks'] == [], zone0)
    zone1, slots1, _ = zone_slots(walk, 1)
    ensure(zone1['generation'] == 1 and zone1['pointer'] == 4, zone1)
    ensure(slots1[0]['bytes'] == 'd0d0d0d0' and slots1[0]['references'] == [8], slots1[0])
    ensure(len(slots1[1]['references']) == 30
           and slots1[1]['references'] == expected_a_refs, slots1[1])
    ensure(len(slots1[2]['references']) == 31 and slots1[2]['bytes'] == '00000000', slots1[2])
    ensure(len(slots1[3]['references']) == 31 and slots1[3]['bytes'] == 'c3c3c3c3', slots1[3])
    for zone_index in (2, 3):
        zone, slots, _ = zone_slots(walk, zone_index)
        ensure(zone['generation'] == 0 and zone['pointer'] == 6 and len(slots) == 6, zone)
        ensure(all(not entry['references'] for entry in slots.values()), zone_index)

    # 整批确认后副本可独立释放：释放 LBA12 只删一条引用，共享物理块仍被其余地址使用。
    released_copy = walk.call('trim', body={'start': 12, 'count': 1})
    ensure(released_copy['released'] == [12], released_copy)
    ensure(read_hex(walk, 12, 1) == [None], '释放副本后应成为空洞')
    _, slots1_after_trim, _ = zone_slots(walk, 1)
    ensure(len(slots1_after_trim[1]['references']) == 29
           and 12 not in slots1_after_trim[1]['references'], slots1_after_trim[1])

    # 原件也可独立覆写：LBA0 追加到 1 区第 4 槽（物理 12），不影响其余 A 副本。
    overwrite_original = walk.write(0, 'eeeeeeee')
    original_spot = overwrite_original['blocks'][0]
    ensure((original_spot['zone'], original_spot['slot'], original_spot['physical']) == (1, 4, 12),
           original_spot)
    ensure(read_hex(walk, 16, 1) == ['a1a2a3a4'] and read_physical(walk, 16, 1) == [9],
           '原件覆写不应影响共享同一物理块的副本')

    # 释放刚覆写的原件地址；其新 grain 转陈旧，其余引用与物理实占继续可核对。
    released_original = walk.call('trim', body={'start': 0, 'count': 1})
    ensure(released_original['released'] == [0], released_original)
    ensure(read_hex(walk, 0, 1) == [None], '释放原件后应成为空洞')
    ensure(read_hex(walk, 16, 1) == ['a1a2a3a4'], '其余副本必须仍读对')

    final_totals = walk.layout()['totals']
    ensure(final_totals['references'] == 91, final_totals)
    ensure((final_totals['live'], final_totals['stale'], final_totals['grains'],
            final_totals['tail']) == (4, 13, 17, 7), final_totals)
    _, final_slots1, _ = zone_slots(walk, 1)
    ensure(len(final_slots1[1]['references']) == 28 and 0 not in final_slots1[1]['references']
           and 12 not in final_slots1[1]['references'], final_slots1[1])

    journal = walk.call('journal', query='?after=0&limit=100')
    copy_entries = [entry for entry in journal['entries']
                    if entry['command'] == 'copy' and entry['outcome'] == 'accepted']
    clean_entries = [entry for entry in journal['entries']
                     if entry['command'] == 'clean' and entry['outcome'] == 'accepted']
    ensure(any(entry['details'].get('copies') == 30 for entry in copy_entries), journal['entries'])
    ensure(any(entry['details'].get('moved') == 3
               and entry['details'].get('references') == 92 for entry in clean_entries),
           journal['entries'])

    return {
        'reset_zone': 1,
        'overwritten_copy': {'logical': 8, 'data': 'd0d0d0d0', 'physical': 8},
        'clean': {'moved_physical_blocks': applied['physical_written'],
                  'references_repointed': applied['references'],
                  'dest_physical': [9, 10, 11], 'net_tail': applied['net_tail']},
        'after_clean_totals': {key: totals[key] for key in
                               ('references', 'live', 'stale', 'grains', 'tail', 'gap')},
        'final_totals': {key: final_totals[key] for key in
                         ('references', 'live', 'stale', 'grains', 'tail')},
        'journal_copy_batches': len(copy_entries),
        'journal_clean_commits': len(clean_entries),
    }


def run():
    with TemporaryDirectory(prefix='windstep-copy-replay-') as temp:
        state_path = Path(temp) / 'copy-replay-media.sqlite3'
        with serve(state_path) as url:
            walk = Walk(url)
            device = walk.provision(name='故障回放副本介质', geometry=COPY_GEOMETRY)
            device_id = device['id']
            evidence = {}
            evidence['seed'] = seed_main(walk)
            print('[1/5] 来源与满盘准备完成（零块/空洞/受害者/24 槽写满）', flush=True)
            evidence['fanout'] = fanout_copy(walk)
            print('[2/5] 单批 30 份共享复制完成（无可用追加槽）', flush=True)
            evidence['reads'] = verify_fanout_reads(walk)
            print('[3/5] 30 份副本读回、零块/空洞/共享落点与区图引用核对完成', flush=True)
            evidence['overlap_rejection'] = verify_overlap_rejection(walk)
            evidence['cross_cover'] = verify_cross_cover(url)
            print('[4/5] 交叉覆盖快照与重叠拒绝复现完成', flush=True)
            before_restart = walk.layout()

        with serve(state_path) as url:
            reopened = Walk(url, device_id)
            ensure(reopened.layout() == before_restart, '重启后布局与重启前不一致')
            evidence['restart_layout_matches'] = True
            evidence['post_restart'] = post_restart(reopened)
            print('[5/5] 重启后腾区、覆写副本、整理与引用/实占核对完成', flush=True)

    report = {'workflow': 'copy-replay', 'restarted': True, 'ok': True, 'observed': evidence}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def main():
    run()


if __name__ == '__main__':
    main()

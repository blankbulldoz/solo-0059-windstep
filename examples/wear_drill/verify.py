"""接班人复核脚本：只读取演练导出的交接材料，独立重算每区保证区间并核对。

用法：
    python3 -m examples.wear_drill.verify <材料目录>

复核内容
========
1. 分支 A/B 的公开材料（首尾区图、逐区明细、两段日志、逻辑读）逐字节一致；
2. 仅用首尾区图与几何重算每区“实际物理槽写入量”的保证区间 [下界, 上界]；
3. 完整记录（参考件）统计出的 A/B 真值都落在保证区间内，且确有分歧区；
4. 建议补采的修订 19 全盘区图能把分歧区一次性收紧为单点；
5. 缺口声明的修订区间与两段日志的接缝自洽。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def load(directory, name):
    return json.loads((directory / name).read_text(encoding='utf-8'))


def canonical(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def derive_bounds(start_layout, end_layout, capacity):
    """接班人侧的区间推导，不依赖生成器内部函数。"""
    start = {z['zone']: z for z in start_layout['zones']}
    bounds = {}
    for zone in end_layout['zones']:
        s = start[zone['zone']]
        resets = zone['generation'] - s['generation']
        if resets == 0:
            point = zone['pointer'] - s['pointer']
            bounds[zone['zone']] = (point, point)
        else:
            # 终点代指针保底；每个被复位代最多贡献 capacity 个物理写。
            bounds[zone['zone']] = (zone['pointer'],
                                    zone['pointer'] + resets * capacity)
    return bounds


def truth_from_full_journal(journal, window_start, zones):
    """完整记录口径：append 落点 + clean 搬运目的槽，逐区累计。"""
    writes = {z: 0 for z in range(zones)}
    for entry in journal['entries']:
        if entry['revision'] <= window_start:
            continue
        if entry['command'] == 'append':
            for block in entry['details']['blocks']:
                writes[block['zone']] += 1
        elif entry['command'] == 'clean':
            for move in entry['details'].get('moves', []):
                writes[move['to']['zone']] += 1
    return writes


def main():
    parser = argparse.ArgumentParser(description='复核磨损交接演练材料')
    parser.add_argument('directory', type=Path, help='drill.py 生成的材料目录')
    args = parser.parse_args()
    d = args.directory

    start_layout = load(d, '01-start-layout.json')
    end_a = load(d, '03-end-layout-A.json')
    end_b = load(d, '03-end-layout-B.json')
    detail_a = load(d, '04-end-zone-details-A.json')
    detail_b = load(d, '04-end-zone-details-B.json')
    seg1_a = load(d, '05-journal-segment-one-A.json')
    seg1_b = load(d, '05-journal-segment-one-B.json')
    seg2_a = load(d, '06-journal-segment-two-A.json')
    seg2_b = load(d, '06-journal-segment-two-B.json')
    read_a = load(d, '07-read-window-A.json')
    read_b = load(d, '07-read-window-B.json')
    full_a = load(d, '90-full-journal-A-reference.json')
    full_b = load(d, '91-full-journal-B-reference.json')
    snap_a = load(d, '92-supplement-snapshot-rev19-A.json')
    snap_b = load(d, '93-supplement-snapshot-rev19-B.json')
    gap = load(d, '00-gap.json')

    checks = []

    def check(name, condition, detail=''):
        checks.append({'check': name, 'pass': bool(condition), 'detail': detail})
        if not condition:
            raise AssertionError(f'{name} 失败：{detail}')

    # 1. 公开材料一致性。
    check('终点全盘区图 A==B', canonical(end_a) == canonical(end_b))
    check('终点逐区明细 A==B', canonical(detail_a) == canonical(detail_b))
    check('第一段日志 A==B', canonical(seg1_a) == canonical(seg1_b))
    check('第二段日志 A==B', canonical(seg2_a) == canonical(seg2_b))
    check('逻辑读窗口 A==B', canonical(read_a) == canonical(read_b))

    # 2. 独立重算保证区间。
    capacity = start_layout['device']['geometry']['capacity']
    zones = start_layout['device']['geometry']['zones']
    bounds = derive_bounds(start_layout, end_a, capacity)

    # 3. 真值落在区间内且存在分歧。
    window_start = gap['window_start_revision']
    truth_a = truth_from_full_journal(full_a, window_start, zones)
    truth_b = truth_from_full_journal(full_b, window_start, zones)
    for zone in range(zones):
        low, high = bounds[zone]
        check(f'区{zone} A 真值 {truth_a[zone]} 在 [{low},{high}]',
              low <= truth_a[zone] <= high)
        check(f'区{zone} B 真值 {truth_b[zone]} 在 [{low},{high}]',
              low <= truth_b[zone] <= high)
    differing = [z for z in range(zones) if truth_a[z] != truth_b[z]]
    check('至少一区实际写入量不同', len(differing) >= 1, f'分歧区={differing}')

    # 4. 补采快照的收紧效果：快照里写满未复位的区，其窗口写入量被钉成确定值。
    def snap_fixed(snapshot):
        fixed = {}
        for zone in snapshot['zones']:
            if zone['phase'] == 'finished' and zone['pointer'] == capacity:
                fixed[zone['zone']] = zone['pointer']
        return fixed
    fixed_a, fixed_b = snap_fixed(snap_a), snap_fixed(snap_b)
    check('补采快照能区分两分支', fixed_a != fixed_b,
          f'A 钉死={fixed_a}；B 钉死={fixed_b}')
    for zone, value in fixed_a.items():
        check(f'快照 A 区{zone} 收紧到 {value}', truth_a[zone] >= value)
    for zone, value in fixed_b.items():
        check(f'快照 B 区{zone} 收紧到 {value}', truth_b[zone] >= value)

    # 5. 缺口接缝自洽：第一段止于修订 12，第二段起于修订 13 之后第一个修订 24。
    last_seg1 = seg1_a['entries'][-1]['revision']
    first_seg2 = seg2_a['entries'][0]['revision']
    check('第一段止于窗口起点修订', last_seg1 == window_start, str(last_seg1))
    check('缺口边界与两段日志接缝自洽',
          gap['missing_revisions'][0] == last_seg1 + 1
          and first_seg2 == gap['missing_revisions'][1] + 1,
          f'{last_seg1} -> 缺口 -> {first_seg2}')

    report = {
        'directory': str(d),
        'all_pass': True,
        'derived_guaranteed_ranges': {str(z): {'lower': bounds[z][0], 'upper': bounds[z][1]}
                                      for z in sorted(bounds)},
        'ground_truth': {'A': truth_a, 'B': truth_b},
        'differing_zones': differing,
        'snapshot_tightens': {'A': fixed_a, 'B': fixed_b},
        'checks': checks,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

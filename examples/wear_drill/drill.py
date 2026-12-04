"""磨损观测交接演练：用风阶公开 HTTP 接口造出两条无法仅靠交接材料区分的合法操作史。

背景
----
采集器在一个观测窗口内只能保留：
  1. 窗口起点的完整区图（含逐区明细）；
  2. 窗口终点的完整区图（含逐区明细）；
  3. 同一设备两段只增命令日志；
  4. 两段日志之间缺失日志的修订号区间（缺口）。

本脚本在独立临时介质上启动真实风阶 HTTP 服务，先跑两机完全相同的公共前缀，
再把介质文件复制成两份，分别执行两套始终合法的操作（分支 A / 分支 B）。
两条操作史产出字节级一致的公开交接材料，但缺口内至少一个区的实际物理槽
写入量不同。接班人可按 ``HANDOFF.md`` 逐区复核，并在缺口内补采一次全盘区图
即可收紧范围。

只使用公开接口（provision / append / trim / close / finish / reset / plan /
clean / layout / zone / read / journal）。介质文件仅用于重启复用与“完整记录
回头核实”，不参与材料判定。

用法：
    python3 -m examples.wear_drill.drill --out <输出目录>
"""

from __future__ import annotations

import argparse
import json
import shutil
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import Request, urlopen

from windstep.protocol import PREFIX
from windstep.server import make_server

# 默认几何（与 examples.media_walk 一致）：4 区、跨度 6、可写容量 4、
# 开放额度 1、活跃额度 2。
GEOMETRY = {'zones': 4, 'span': 6, 'capacity': 4, 'block_bytes': 4,
            'logical_blocks': 48, 'open_limit': 1, 'active_limit': 2}
# 每个物理块固定 4 字节；演练用可辨识的递增字节，所有块内容一致。
BLOCK = '01020304'
WINDOW_START_REVISION = 12      # 公共前缀结束、窗口起点 L_start 的介质修订号
# 缺口：两段日志之间缺失的修订号（半开区间）。
GAP_REVISIONS = range(13, 26)   # 修订 13..25，共 13 个介质变化
# 补采建议：缺口内第一个隐藏写周期“写完尚未复位”的时点。
SNAPSHOT_REVISION = 19


class HttpError(RuntimeError):
    def __init__(self, status, payload):
        super().__init__(f'HTTP {status}: {payload}')
        self.status = status
        self.payload = payload


class Client:
    """风阶公开 HTTP 接口的薄封装，所有方法只发 README 记载的请求。"""

    def __init__(self, url, device):
        self.base = f'{url}{PREFIX}/devices/{device}'

    def call(self, action='', query='', body=None):
        data = None if body is None else json.dumps(body).encode()
        request = Request(self.base + '/' + action + query, data=data,
                          headers={'Content-Type': 'application/json'})
        with urlopen(request, timeout=5) as response:
            return response.status, json.load(response)

    def append(self, start, hexstr, zone=None):
        body = {'start': start, 'hex': hexstr}
        if zone is not None:
            body['zone'] = zone
        status, result = self.call('append', body=body)
        if status != 200:
            raise HttpError(status, result)
        return result

    def append_blocks(self, start, count, zone):
        """写 count 个连续块；首块负责开区，其余块沿用已开放区。

        open_limit=1 时，同一笔多块写在每次选区时都会重查开放额度；
        已开放区继续追加不会二次占额度，但跨区会被拒。因此这里拆成
        “1 块开区 + 余下追加”两笔，保证在任何额度状态下都合法。
        """
        first = self.append(start, BLOCK, zone)
        rest = []
        if count > 1:
            rest = self.append(start + 1, BLOCK * (count - 1), zone)['blocks']
        return first['blocks'] + rest

    def command(self, action, zone, token=None):
        body = {'zone': zone}
        if token is not None:
            body['token'] = token
        status, result = self.call(action, body=body)
        if status != 200:
            raise HttpError(status, result)
        return result

    def trim(self, start, count):
        status, result = self.call('trim', body={'start': start, 'count': count})
        if status != 200:
            raise HttpError(status, result)
        return result

    def layout(self, zone=None):
        query = f'?zone={zone}' if zone is not None else ''
        return self.call('layout', query)[1]

    def zone_detail(self, zone):
        return self.call('zone', f'?zone={zone}')[1]

    def read(self, start, count):
        return self.call('read', f'?start={start}&count={count}')[1]

    def plan(self, zone):
        return self.call('plan', f'?zone={zone}')[1]

    def clean(self, zone):
        token = self.plan(zone)['token']
        return self.command('clean', zone, token)

    def journal(self, after=0, limit=100):
        return self.call('journal', f'?after={after}&limit={limit}')[1]


@contextmanager
def serve(path):
    with make_server(path, 0) as server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02})
        worker.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            worker.join()


def provision(url):
    body = json.dumps({'name': '磨损交接演练', 'geometry': GEOMETRY}).encode()
    request = Request(f'{url}{PREFIX}/devices', data=body,
                      headers={'Content-Type': 'application/json'})
    with urlopen(request, timeout=5) as response:
        assert response.status == 201
        return json.load(response)['id']


# ------------------------- 操作史（全部为合法命令） -------------------------

def common_prefix(c):
    """两条分支共用的窗口外前缀，结束于窗口起点 L_start（修订 12）。"""
    c.append_blocks(0, 2, zone=0)      # 区0 代0：槽0(L0)、槽1(L1)
    c.append(0, BLOCK, zone=0)         # 覆盖 L0 -> 槽2；槽0 转陈旧
    c.command('close', 0)
    c.append_blocks(0, 1, zone=1)      # 区1 代0：槽0(L0)
    c.command('finish', 1)             # 释放活跃额度
    c.trim(0, 1)                       # 释放 L0
    c.command('reset', 1)              # 区1 -> 代1 空
    c.append_blocks(0, 1, zone=2)      # 区2 代0：槽0(L0)
    c.append(0, BLOCK, zone=2)         # 覆盖 L0 -> 槽1；槽0 转陈旧
    c.trim(0, 1)                       # 释放 L0
    c.command('reset', 2)              # 区2 -> 代1 空


def hidden_cycle(c, zone, blocks, logical_start=0):
    """缺口内一个“开区写满/写浅 -> 全释放 -> 复位”的完整隐藏周期。

    物理块一旦写入即计入磨损，即使本周期末整代被复位删除。
    """
    written = c.append_blocks(logical_start, blocks, zone)
    c.trim(logical_start, blocks)
    c.command('reset', zone)
    return written


def branch_gap(c, branch, snapshot_holder=None):
    """缺口内两条不同的合法操作史，命令数、修订推进与最终区状态完全一致。

    公共部分先做一次真实整理：先在区3 开一个槽（让它成为唯一开放区），
    再把区0 仅剩的有效块 L1 整理搬到区3 —— 这是一次真实物理写，计入
    区3 磨损。随后释放并复位区3。若提供 snapshot_holder，则在首个隐藏
    写周期“写完尚未复位”的修订 19 时点采一份全盘区图（模拟采集器
    唯一一次补采机会）。
    """
    c.command('finish', 0)                       # 区0 关闭 -> 已结束（两侧相同）
    c.append_blocks(0, 1, zone=3)                # 开区3：槽0(L0)，使其成为开放区
    c.clean(0)                                   # L1 搬入区3 槽1，区0 -> 代1 空
    c.trim(0, 2)                                 # 释放 L0、L1
    c.command('reset', 3)                        # 区3 -> 代1 空
    if branch == 'A':
        c.append_blocks(0, 4, zone=3)            # 区3 代1 写满 4 槽，尚未复位
        if snapshot_holder is not None:
            snapshot_holder['snapshot'] = c.layout()
        c.trim(0, 4)
        c.command('reset', 3)                    # 区3 -> 代2 空
        hidden_cycle(c, zone=2, blocks=2)        # 区2：写 2 槽后复位
    else:
        c.append_blocks(0, 4, zone=2)            # 区2 代1 写满 4 槽，尚未复位
        if snapshot_holder is not None:
            snapshot_holder['snapshot'] = c.layout()
        c.trim(0, 4)
        c.command('reset', 2)                    # 区2 -> 代2 空
        hidden_cycle(c, zone=3, blocks=2)        # 区3：写 2 槽后复位


def play_segment_two(c):
    """第二段日志（缺口之后，两侧完全相同）：区1 代1 写满 4 槽自动结束。"""
    c.append_blocks(5, 4, zone=1)


# ------------------------------ 材料采集 -----------------------------------

@dataclass
class HandoffMaterial:
    start_layout: dict
    start_details: dict
    end_layout: dict
    end_details: dict
    journal_segment_one: dict
    journal_segment_two: dict
    read_window: dict


def capture_window(c):
    start_layout = c.layout()
    start_details = {str(z): c.zone_detail(z) for z in range(GEOMETRY['zones'])}
    return start_layout, start_details


def run_branch(media_path, device_id, branch):
    snapshot_holder = {}
    with serve(media_path) as url:
        c = Client(url, device_id)
        branch_gap(c, branch, snapshot_holder)
        play_segment_two(c)
        end_layout = c.layout()
        end_details = {str(z): c.zone_detail(z) for z in range(GEOMETRY['zones'])}
        full_journal = c.journal(limit=100)
        read_window = c.read(0, 12)
    snapshot = snapshot_holder['snapshot']
    assert snapshot['device']['revision'] == SNAPSHOT_REVISION, snapshot['device']
    # 第一段：seq 1..13（含窗口起点修订 12 的 reset）；第二段：seq 27..28（修订 26..27）。
    segment_one = {
        'title': '窗口前第一段命令日志（seq 1..13，止于窗口起点修订 12）',
        **filter_journal(full_journal, 0, WINDOW_START_REVISION),
    }
    segment_two = {
        'title': '窗口后第二段命令日志（seq 27..28，修订 26..27；缺口为修订 13..25）',
        **filter_journal(full_journal, 26, None),
    }
    return HandoffMaterial(None, None, end_layout, end_details,
                           segment_one, segment_two, read_window), full_journal, snapshot


def filter_journal(full_journal, after, max_revision):
    entries = [e for e in full_journal['entries']
               if e['seq'] > after and (max_revision is None or e['revision'] <= max_revision)]
    return {'entries': entries, 'next': entries[-1]['seq'] if entries else after,
            'more': False}

def normalize(payload):
    """JSON 规范化用于字节级比对。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)


def build(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='windstep-wear-') as temp:
        media_a = Path(temp) / 'branch-a.sqlite3'
        media_b = Path(temp) / 'branch-b.sqlite3'
        with serve(media_a) as url:
            device_id = provision(url)
            c = Client(url, device_id)
            common_prefix(c)
            start_layout, start_details = capture_window(c)
        shutil.copy(media_a, media_b)

        material_a, journal_a, snapshot_a = run_branch(media_a, device_id, 'A')
        material_b, journal_b, snapshot_b = run_branch(media_b, device_id, 'B')
        material_a.start_layout = start_layout
        material_a.start_details = start_details
        material_b.start_layout = start_layout
        material_b.start_details = start_details

        truth_a, truth_b, bounds = verify(
            material_a, material_b, journal_a, journal_b, snapshot_a, snapshot_b)

    write_artifacts(out, material_a, material_b, journal_a, journal_b,
                    snapshot_a, snapshot_b, device_id, truth_a, truth_b, bounds)
    return out


def verify(ma, mb, ja, jb, snapshot_a, snapshot_b):
    # 1) 起点材料同源；终点区图、逐区明细、逻辑读字节级一致。
    assert normalize(ma.start_layout) == normalize(mb.start_layout)
    assert normalize(ma.start_details) == normalize(mb.start_details)
    assert normalize(ma.end_layout) == normalize(mb.end_layout), '终点区图不一致'
    assert normalize(ma.end_details) == normalize(mb.end_details), '终点区明细不一致'
    assert normalize(ma.read_window) == normalize(mb.read_window), '逻辑读结果不一致'

    # 2) 两段日志的命令、成败、修订轨迹完全一致，且演练只含成功命令。
    def skeleton(journal):
        return [(e['seq'], e['revision'], e['command'], e['outcome'])
                for e in journal['entries']]
    assert skeleton(ja) == skeleton(jb), '日志轨迹不一致'
    assert all(e['outcome'] == 'accepted' for e in ja['entries']), '演练只允许成功命令'

    # 3) 缺口边界与声明一致（修订 13..25）。
    gap_revisions = [e['revision'] for e in ja['entries']
                     if WINDOW_START_REVISION < e['revision'] < 26]
    assert gap_revisions == list(GAP_REVISIONS), gap_revisions

    # 4) 完整记录口径下，两条分支至少一区实际物理槽写入量不同。
    truth_a = physical_writes(ja)
    truth_b = physical_writes(jb)
    assert truth_a != truth_b
    assert truth_a[2] != truth_b[2] and truth_a[3] != truth_b[3]

    # 5) 每个区的真值都落在仅由公开材料推出的保证区间内。
    bounds = guaranteed_bounds(ma)
    for zone in range(GEOMETRY['zones']):
        low, high = bounds[zone]
        assert low <= truth_a[zone] <= high, (zone, truth_a[zone], bounds)
        assert low <= truth_b[zone] <= high, (zone, truth_b[zone], bounds)

    # 6) 补采时点的全盘区图确实能把分歧区收紧成单点真值。
    pa = snapshot_pointers(snapshot_a)
    pb = snapshot_pointers(snapshot_b)
    assert pa != pb, '补采快照必须能区分两条分支'
    return truth_a, truth_b, bounds


def physical_writes(journal):
    """从完整日志统计窗口内每区实际写过的物理槽数。

    业务覆盖写（append 的每个落点）与整理搬运（clean 的每个 moves 目的槽）
    都计入，即使所在代后来被复位删除。仅用于“完整记录回头核实”，不依赖
    任何内部接口。
    """
    writes = {z: 0 for z in range(GEOMETRY['zones'])}
    for entry in journal['entries']:
        if entry['revision'] <= WINDOW_START_REVISION:
            continue
        if entry['command'] == 'append':
            for block in entry['details']['blocks']:
                writes[block['zone']] += 1
        elif entry['command'] == 'clean':
            for move in entry['details'].get('moves', []):
                writes[move['to']['zone']] += 1
    return writes


def guaranteed_bounds(material):
    """仅依据公开交接材料（首尾区图 + 几何 + 缺口修订数）推出的每区保证区间。

    记号：容量 C=4；区 z 在起点/终点的代次为 g_s/g_e、指针为 p_s/p_e。
      * g_e == g_s（窗口内未复位）：窗口内该区写入量被首尾指针差钉死，
        下界=上界=p_e - p_s。
      * g_e > g_s（窗口内复位 r=g_e-g_s 次）：终点代的 p_e 个槽一定是
        窗口内写的（下界 p_e）；此前 r 个被复位代每代最多写 C 槽，故
        上界 p_e + r*C。起点代在第一次复位前的窗口内追加同样落在被
        删除的代里，已包含在 r*C 之内。
    本演练两条分支里所有复位都发生在缺口内，r 可直接由首尾代次相减得到。
    """
    capacity = GEOMETRY['capacity']
    start_zones = {z['zone']: z for z in material.start_layout['zones']}
    end_zones = {z['zone']: z for z in material.end_layout['zones']}
    bounds = {}
    for zone in range(GEOMETRY['zones']):
        s = start_zones[zone]
        e = end_zones[zone]
        resets = e['generation'] - s['generation']
        if resets == 0:
            low = high = e['pointer'] - s['pointer']
        else:
            low = e['pointer']
            high = e['pointer'] + resets * capacity
        bounds[zone] = (low, high)
    return bounds


def snapshot_pointers(snapshot):
    if snapshot is None:
        return {}
    return {z['zone']: (z['phase'], z['generation'], z['pointer']) for z in snapshot['zones']}


def write_json(path, payload):
    path.write_text(normalize(payload) + '\n', encoding='utf-8')


def write_artifacts(out, ma, mb, ja, jb, snap_a, snap_b, device_id,
                    truth_a, truth_b, bounds):
    gap_descriptor = {
        'device': device_id,
        'window_start_revision': WINDOW_START_REVISION,
        'window_end_revision': ma.end_layout['device']['revision'],
        'missing_revisions': [min(GAP_REVISIONS), max(GAP_REVISIONS)],
        'missing_revision_count': len(list(GAP_REVISIONS)),
        'note': '缺口覆盖修订 13..25（半开区间语义：13 起、26 止），'
                '两段日志在修订 12 与 26 处相接，期间可能发生整理与复位。',
    }
    write_json(out / '00-gap.json', gap_descriptor)
    write_json(out / '01-start-layout.json', ma.start_layout)
    write_json(out / '02-start-zone-details.json', ma.start_details)
    write_json(out / '03-end-layout-A.json', ma.end_layout)
    write_json(out / '03-end-layout-B.json', mb.end_layout)
    write_json(out / '04-end-zone-details-A.json', ma.end_details)
    write_json(out / '04-end-zone-details-B.json', mb.end_details)
    write_json(out / '05-journal-segment-one-A.json', ma.journal_segment_one)
    write_json(out / '05-journal-segment-one-B.json', mb.journal_segment_one)
    write_json(out / '06-journal-segment-two-A.json', ma.journal_segment_two)
    write_json(out / '06-journal-segment-two-B.json', mb.journal_segment_two)
    write_json(out / '07-read-window-A.json', ma.read_window)
    write_json(out / '07-read-window-B.json', mb.read_window)
    # 完整记录属于“回头核实”材料，不属于采集器当时能交出的公开证据。
    write_json(out / '90-full-journal-A-reference.json', ja)
    write_json(out / '91-full-journal-B-reference.json', jb)
    write_json(out / '92-supplement-snapshot-rev19-A.json', snap_a)
    write_json(out / '93-supplement-snapshot-rev19-B.json', snap_b)

    truth_a = physical_writes(ja)
    truth_b = physical_writes(jb)
    bounds = guaranteed_bounds(ma)
    summary = {
        'device_id': device_id,
        'geometry': GEOMETRY,
        'public_materials_identical': {
            'end_layout': normalize(ma.end_layout) == normalize(mb.end_layout),
            'end_zone_details': normalize(ma.end_details) == normalize(mb.end_details),
            'journal_skeleton': [(e['seq'], e['revision'], e['command'], e['outcome'])
                                 for e in ja['entries']]
            == [(e['seq'], e['revision'], e['command'], e['outcome']) for e in jb['entries']],
            'read_window': normalize(ma.read_window) == normalize(mb.read_window),
        },
        'per_zone_guaranteed_range_from_public_evidence': {
            str(z): {'lower': bounds[z][0], 'upper': bounds[z][1]} for z in bounds},
        'ground_truth_from_full_records': {'A': truth_a, 'B': truth_b},
        'recommended_single_supplement': {
            'kind': '全盘区图 layout（不是单区明细）',
            'revision': SNAPSHOT_REVISION,
            'why': '该时点两个分支的首个隐藏写周期都已写满但尚未复位，'
                   '一次 layout 同时看到区2/区3 的开放指针，直接把两区范围收紧为单点。',
            'snapshot_pointers_A': snapshot_pointers(snap_a),
            'snapshot_pointers_B': snapshot_pointers(snap_b),
        },
    }
    write_json(out / '99-summary.json', summary)


def main():
    parser = argparse.ArgumentParser(description='生成风阶磨损观测交接演练材料')
    parser.add_argument('--out', default='wear_handoff', help='材料输出目录')
    args = parser.parse_args()
    out = build(args.out)
    print(json.dumps({'ok': True, 'out': str(out),
                      'files': sorted(p.name for p in out.iterdir())},
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

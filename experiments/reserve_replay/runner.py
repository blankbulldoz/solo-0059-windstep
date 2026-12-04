"""演练入口：构造盘面、回放两种规则、关键放行点换写复核，并落盘回执证据。

运行：python3 -m experiments.reserve_replay.runner
输出：experiments/output/ 下的 JSON 全量轨迹与 Markdown 汇总。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from .boards import BUILDERS, GEOMETRY, verify_board
from .client import WindClient, windstep_server
from .policies import PolicyPlayer
from .workloads import LOADS, SWAP_POINTS, swapped_workload

OUTPUT_DIR = Path(__file__).resolve().parent.parent / 'output'
BOARDS = ('A', 'B')
RULES = ('fixed', 'dynamic')
LOAD_NAMES = ('short', 'long')


def _serialize(result):
    return {
        'rule': result.rule, 'board': result.board, 'load': result.load,
        'swapped': result.swapped,
        'accepted': result.accepted, 'blocked': result.blocked,
        'cleans': result.cleans, 'closes': result.closes,
        'moved_total': result.moved_total, 'net_tail_total': result.net_tail_total,
        'steps': [vars(step) for step in result.steps],
    }


def _fresh_device(temp_dir: Path, label: str):
    state = temp_dir / f'{label}.sqlite3'
    return state


def run_one(temp_dir: Path, board: str, rule: str, load_name: str, workload, swapped: bool):
    """在独立介质上构造同一盘面，再按指定规则回放。"""
    state = _fresh_device(temp_dir, f'b{board}-{rule}-{load_name}{"-swap" if swapped else ""}')
    with windstep_server(state) as url:
        client = WindClient(url)
        client.provision(f'盘面{board}-{rule}-{load_name}', GEOMETRY)
        BUILDERS[board](client)
        layout = client.layout()
        problems = verify_board(layout, board)
        journal_before = len(client.journal()['entries'])
        player = PolicyPlayer(client, rule, board, load_name, swapped)
        result = player.play(workload)
        journal_after = client.journal(after=0, limit=100)
        final_layout = client.layout()
    evidence = {
        'verify_problems': problems,
        'start_totals': layout['totals'],
        'end_totals': final_layout['totals'],
        'end_zones': final_layout['zones'],
        'journal_entries': len(journal_after['entries']) - journal_before,
        'journal_refused': sum(1 for entry in journal_after['entries'][journal_before:]
                               if entry['outcome'] == 'refused'),
        'replay': _serialize(result),
    }
    return evidence


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    report = {'geometry': GEOMETRY, 'scenarios': [], 'gate_checks': []}
    with TemporaryDirectory(prefix='windstep-reserve-') as temp:
        temp_dir = Path(temp)
        for board in BOARDS:
            for load_name in LOAD_NAMES:
                workload = LOADS[load_name]
                pair = {}
                for rule in RULES:
                    pair[rule] = run_one(temp_dir, board, rule, load_name, workload, False)
                report['scenarios'].append({'board': board, 'load': load_name, 'rules': pair})
                # 关键放行点：换另一类合法写，再把两种规则各跑一遍。
                for point in SWAP_POINTS[(board, load_name)]:
                    alt = swapped_workload(load_name, point)
                    swap_pair = {}
                    for rule in RULES:
                        swap_pair[rule] = run_one(temp_dir, board, rule, load_name, alt, True)
                    report['gate_checks'].append({
                        'board': board, 'load': load_name, 'point': point,
                        'swapped_item': alt[point]['id'], 'rules': swap_pair,
                    })
    raw_path = OUTPUT_DIR / 'reserve_replay_trace.json'
    raw_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'全量回执轨迹已写入 {raw_path}')
    failures = []
    for scenario in report['scenarios']:
        for rule, evidence in scenario['rules'].items():
            if evidence['verify_problems']:
                failures.append((scenario['board'], scenario['load'], rule,
                                 evidence['verify_problems']))
    if failures:
        raise AssertionError(f'盘面构造核对失败：{failures}')
    from .verify import reconcile
    reconcile(report)
    from .digest import write_digest
    digest_path = write_digest(report)
    print(f'手册汇总已写入 {digest_path}')
    _print_console_summary(report)
    return report


def _print_console_summary(report):
    print('\n== 基线回放（同盘面、同待发顺序，两种规则）==')
    for scenario in report['scenarios']:
        print(f"盘面{scenario['board']} / {scenario['load']}负载")
        for rule in RULES:
            evidence = scenario['rules'][rule]
            replay = evidence['replay']
            print(f"  {rule:8s} 放行{len(replay['accepted'])}笔 挡停{len(replay['blocked'])}笔 "
                  f"整理{len(replay['cleans'])}次 搬运{replay['moved_total']}块 "
                  f"净增尾{replay['net_tail_total']} 关区{replay['closes']} "
                  f"日志拒令{evidence['journal_refused']} 构造核对{evidence['verify_problems'] or 'OK'}")
    print('\n== 关键放行点换写复核 ==')
    for gate in report['gate_checks']:
        print(f"盘面{gate['board']} / {gate['load']} / 第{gate['point'] + 1}笔换为 {gate['swapped_item']}")
        for rule in RULES:
            replay = gate['rules'][rule]['replay']
            blocked = [f"{b['item']}:{b['code']}" for b in replay['blocked']]
            print(f"  {rule:8s} 放行{len(replay['accepted'])}笔 挡停{len(replay['blocked'])}笔 "
                  f"整理{len(replay['cleans'])}次 搬运{replay['moved_total']}块 "
                  f"挡停明细={blocked or '无'}")


if __name__ == '__main__':
    main()

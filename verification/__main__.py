"""验收入口：python3 -m verification [split|long|all] [--output 路径] [--replay 报告]。"""

import argparse
import json
import sys

from .replay import replay
from .scenarios import run_scenario

SCENARIOS = ('split', 'long')


def _report(name):
    report = run_scenario(name)
    if not report['ok']:
        report['next'] = (f"python3 -m verification {name} --output divergence-{name}.json，"
                          f"再 python3 -m verification --replay divergence-{name}.json")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='风阶独立验收：真实 HTTP 入口 + 第二实现模型')
    parser.add_argument('scenario', nargs='?', default='all', choices=(*SCENARIOS, 'all'))
    parser.add_argument('--output', type=str, help='把完整报告（含可重放轨迹）写入该路径')
    parser.add_argument('--replay', type=str, metavar='报告路径',
                        help='重放报告里的请求序列并定位首次偏离')
    parser.add_argument('--branch', type=str, help='分叉报告中的轨迹分支（closed/finished）')
    args = parser.parse_args(argv)

    if args.replay:
        result = replay(_load(args.replay), args.branch)
        json.dump(result, sys.stdout, ensure_ascii=False, indent=1)
        sys.stdout.write('\n')
        return 0 if result['ok'] else 1

    chosen = SCENARIOS if args.scenario == 'all' else (args.scenario,)
    reports = [_report(name) for name in chosen]
    output = {'ok': all(report['ok'] for report in reports), 'reports': reports}
    text = json.dumps(output, ensure_ascii=False, indent=1)
    if args.output:
        with open(args.output, 'w', encoding='utf-8') as sink:
            sink.write(text)
            sink.write('\n')
        summary = {'ok': output['ok'], 'output': args.output,
                   'scenarios': [{'scenario': report['scenario'], 'ok': report['ok'],
                                  'guarantees': [item['id'] for item in report['guarantees']],
                                  'divergence': report['divergence'] and
                                  {key: report['divergence'][key]
                                   for key in ('step', 'action', 'label')}}
                                 for report in reports]}
        json.dump(summary, sys.stdout, ensure_ascii=False, indent=1)
    else:
        sys.stdout.write(text)
    sys.stdout.write('\n')
    return 0 if output['ok'] else 1


def _load(path):
    with open(path, encoding='utf-8') as source:
        raw = json.load(source)
    if 'trail' in raw and isinstance(raw['trail'], list):
        return raw
    if 'reports' in raw:
        # 一个“all”报告含多个场景；重放第一个含轨迹的场景。
        for report in raw['reports']:
            if report.get('trail'):
                return report
    raise SystemExit('报告中找不到 trail')


if __name__ == '__main__':
    sys.exit(main())

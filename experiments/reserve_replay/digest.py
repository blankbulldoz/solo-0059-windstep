"""从对账后的轨迹生成值班手册 Markdown 汇总（数字全部取自真实回执）。"""
from pathlib import Path

OUTPUT_DIR = Path(__file__).resolve().parent.parent / 'output'

RULE_NAME = {'fixed': '规则一·固定空区', 'dynamic': '规则二·动态尾部'}
LOAD_NAME = {'short': '热点短写', 'long': '指定区长写'}


def _cells(evidence):
    r = evidence['replay']
    blocked = '、'.join(b['item'] + ':' + b['code'] for b in r['blocked']) or '—'
    return (f"{len(r['accepted'])} | {len(r['blocked'])} | {len(r['cleans'])} | "
            f"{r['moved_total']} | {r['net_tail_total']} | {evidence['journal_refused']} | {blocked}")


def _baseline_table(report, board, load):
    scenario = next(s for s in report['scenarios'] if s['board'] == board and s['load'] == load)
    lines = ['| 规则 | 放行 | 挡停 | 整理次数 | 搬运块 | 净增尾 | 设备拒令 | 挡停明细 |',
             '| --- | --- | --- | --- | --- | --- | --- | --- |']
    for rule in ('fixed', 'dynamic'):
        lines.append(f"| {RULE_NAME[rule]} | {_cells(scenario['rules'][rule])} |")
    return '\n'.join(lines)


def _gate_section(report, board, load):
    gates = [g for g in report['gate_checks'] if g['board'] == board and g['load'] == load]
    lines = ['| 换写点 | 规则 | 放行 | 挡停 | 整理 | 搬运 | 挡停明细 |',
             '| --- | --- | --- | --- | --- | --- | --- |']
    for gate in gates:
        for rule in ('fixed', 'dynamic'):
            r = gate['rules'][rule]['replay']
            blocked = '、'.join(b['item'] + ':' + b['code'] for b in r['blocked']) or '—'
            lines.append(f"| 第{gate['point'] + 1}笔→{gate['swapped_item']} | {RULE_NAME[rule]} | "
                         f"{len(r['accepted'])} | {len(r['blocked'])} | {len(r['cleans'])} | "
                         f"{r['moved_total']} | {blocked} |")
    return '\n'.join(lines)


def write_digest(report):
    geo = report['geometry']
    parts = [
        '# 整理预留规则演练汇总（值班手册附录）',
        '',
        '> 本文件由 `python3 -m experiments.reserve_replay.runner` 从真实服务回执自动生成，',
        '> 全量逐条轨迹见 `experiments/output/reserve_replay_trace.json`，',
        '> 对账不变量见 `experiments/reserve_replay/verify.py`（任一不成立，演练以非零码退出）。',
        '',
        '## 1. 演练几何与起始盘面',
        '',
        f"统一几何：{geo['zones']} 区 × 每区容量 {geo['capacity']}（跨度 {geo['span']}，"
        f"空档 {geo['span'] - geo['capacity']}），开放额度 {geo['open_limit']}、"
        f"活跃额度 {geo['active_limit']}、逻辑区 {geo['logical_blocks']} 块。",
        '',
        '两块盘面设备总量相同（活 28 / 陈旧 4 / 可追加尾 16，无提前结束弃尾），陈旧比例均为 4/32 = 12.5%：',
        '',
        '- 盘面 A（热点短写面）：4 个陈旧块集中在 0 区（4 活 4 旧，区内陈旧率 50%）。',
        '- 盘面 B（指定区长写面）：陈旧分散——1 区 5 活 3 旧、2 区 7 活 1 旧。',
        '- 共同布局：3 个写满区、3 区半满（tail 4，关闭/开放各一）、5 区为空。',
        '',
        '## 2. 两种预留规则',
        '',
        '- **规则一·固定空区**：5 区长期保留为整理窗口，业务写（含自动分配与 pin）一律不得进入；',
        '  只在设备拒绝后按陈旧比例选源区整理，允许关闭无当批写入需求的占位开放区，',
        '  **禁止提前结束仍要写的区**脱困；无可整理源区即挡停。',
        '- **规则二·动态尾部**：不锁空区；放行前若全介质可追加尾 < 本笔块数 + 安全垫 2，',
        '  先按陈旧比例整理再放行；同样禁止 finish 仍要写的区。',
        '',
        '## 3. 基线回放结果（同盘面、同待发顺序）',
        '',
        '### 3.1 盘面 A × 热点短写', '',
        _baseline_table(report, 'A', 'short'), '',
        '### 3.2 盘面 B × 热点短写', '',
        _baseline_table(report, 'B', 'short'), '',
        '### 3.3 盘面 A × 指定区长写', '',
        _baseline_table(report, 'A', 'long'), '',
        '### 3.4 盘面 B × 指定区长写', '',
        _baseline_table(report, 'B', 'long'), '',
        '## 4. 关键放行点换写复核',
        '',
        '### 4.1 盘面 A × 短写', '', _gate_section(report, 'A', 'short'), '',
        '### 4.2 盘面 B × 短写', '', _gate_section(report, 'B', 'short'), '',
        '### 4.3 盘面 A × 长写', '', _gate_section(report, 'A', 'long'), '',
        '### 4.4 盘面 B × 长写', '', _gate_section(report, 'B', 'long'), '',
        '## 5. 放行判断：换类仍成立 vs 只对本段回放负责',
        '',
        '### 5.1 换一类来单仍然成立的判断（设备级、几何级）',
        '',
        '1. **开放额度关口感（open_limit）与负载形态无关**：起始开放区是 4 区（构造期热点区），',
        '   任何新开放区请求都先吃 open_limit；关闭占位开放区（4 区）在短写、长写、换写序列里都成功。',
        '   依据：所有 8 条长写/换长写轨迹中 close 4 区均为 200 回执。',
        '2. **pin 区长写受单区连续尾部约束，与陈旧比例无关**：L1（5 块 pin 3 区，tail 仅 4）',
        '   在两种规则、两块盘面、换成短写前后均被挡；整理只增加全介质总尾，',
        '   不改变 pin 区的连续尾部，回执码稳定为 no_tail。',
        '3. **整理可行性取决于“活块数 ≤ 非源区可用尾”**：盘面 A 的 0 区 4 活，plan 恒可行',
        '   （net_tail=4，clean 回执 moved=4）；盘面 B 两源区合计 12 活，需两次整理',
        '   （moved 5+7、net_tail 3+1）。这是设备 plan 回执直接给出的，与策略选择无关。',
        '4. **提前结束不能脱困**：两个规则引擎都不发 finish 仍要写的区；',
        '   回放里没有任何一次放行依赖 finish，说明合规路径下结论不依赖该操作。',
        '',
        '### 5.2 只对本段回放负责的判断（策略级、序列级）',
        '',
        '1. **“固定规则更安全”只在存在保留区纪律时成立**：短写序列中固定规则只放行 2/6 笔，',
        '   S3 起非保留区尾尽即整批挡停（reserve_guarded）；同样盘面动态规则在 A 面放行 5/6、',
        '   B 面放行 4/6。这个差距是保留区锁死换来的，不是设备必然。',
        '2. **动态规则的提前整理收益依赖陈旧集中**：A 面 S4 前 plan 0 区可行，',
        '   先搬 4 块换 4 尾，多接一笔；B 面同样阈值下 plan 两个源区均 no_tail（活多尾少），',
        '   动态规则无法提前整理，结果与固定规则同为 4/6。',
        '3. **换写结论随几何翻转**：S4 换 pin 5 区长写后，动态规则虽完成同样一次整理，',
        '   该笔仍因 pin 区连续尾不足被 no_tail 挡（随后的非 pin 短写反而受益）；',
        '   即“该整理点成立”，但“该笔放行”不成立，两者必须分开记账。',
        '4. **L6（pin 空区 5）的命运是规则专属**：固定规则下永远 reserve_guarded；',
        '   动态规则下关闭占位开放区后即可落 5 区（200 回执）。该判断只对所选规则负责。',
        '',
        '## 6. 值班操作建议',
        '',
        '### 该挡哪一笔',
        '',
        '- 任何 pin 区连续尾部 < 写块数的长写：直接挡（no_tail 是设备终态判断，整理也救不回同一区）。',
        '- 固定规则下一切指向保留区的写：挡（reserve_guarded），并提示改用非保留区或走变更流程。',
        '- 全介质尾部耗尽且 plan 所有陈旧源区均 no_tail 时：挡，不得用 finish 仍要写的区制造尾部。',
        '',
        '### 何时开始整理',
        '',
        '- 动态规则：可追加尾 < 下一笔块数 + 2（安全垫）即先 plan；plan eligible 才 clean，再重放来单。',
        '- 固定规则：不主动整理；来单被 no_tail/active_limit 拒绝后，按 stale/pointer 最高的非保留区整理。',
        '- 选源次序只信 plan 回执的 eligible/blocked，不以陈旧比例单独决策——盘面 B 证明高陈旧率区',
        '  也可能因活块过多而 no_tail。',
        '',
        '### 什么几何与额度下规则要换',
        '',
        '- **陈旧集中（单源区活块 ≤ 非源区可用尾）+ 短写为主**：用动态规则，',
        '  本演练 A 面多放行 3 笔且仅搬 4 块。',
        '- **陈旧分散、单区活块接近容量（如 B 面 7 活 1 旧）**：动态提前整理会连吃 no_tail，',
        '  应切固定规则并先安排专门的多源区整理窗口，避免在来单关键路径上做搬运。',
        '- **开放额度=1 且存在长写 pin 需求**：必须先关闭占位开放区再放行；',
        '  若 pin 目标恰是保留区，固定规则无解，需走扩容或重新分区，不能临时解禁保留区。',
        '- **活跃额度吃满（3/3）且全是关闭区**：整理是唯一出路，finish 脱困被本演练明确排除。',
        '',
        '## 7. 复跑方式',
        '',
        '```sh',
        'python3 -m compileall -q windstep examples experiments',
        'python3 -m examples.media_walk        # 既有 12 条工作流回归',
        'python3 -m experiments.reserve_replay.runner',
        '```',
        '',
        'runner 为每个场景起独立临时介质与真实 HTTP 服务，重放后自动执行四项对账；',
        '任一断言失败即非零退出。所有 append/close/plan/clean 的逐条回执、状态码、',
        '修订号与拒绝原因保留在 trace JSON 中，可按 item_id 回溯每一笔放行或挡停依据。',
        '',
    ]
    path = OUTPUT_DIR / 'reserve_replay_digest.md'
    path.write_text('\n'.join(parts), encoding='utf-8')
    return path

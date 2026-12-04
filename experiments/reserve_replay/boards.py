"""两组陈旧比例相近的起始盘面构造。

统一几何（写在值班手册里的“演练几何”）：
  6 区 × 每区 8 容量槽（跨度 10，几何空档 2/区），
  开放额度 1、活跃额度 3，逻辑区 64 块、块 4 字节。

两块盘面设备总量完全相同（live 28 / stale 4 / tail 16，无提前结束弃尾），
陈旧比例同为 4/32 = 12.5%，区别只在陈旧块的几何分布：

- 盘面 A（热点短写面）：4 个陈旧块集中在 0 区（区内陈旧率 50%，活 4）。
- 盘面 B（指定区长写面）：陈旧分散在 1 区（3 陈旧/5 活）与 2 区（1 陈旧/7 活）。

分配器语义（见 windstep/allocator.py）：自动选区按 开放→关闭→空区 顺序，
因此构造期的覆盖写必须 pin 到 4 区，否则会被关闭的 3 区优先吸走；
工作负载里的热点短写仍保持不指定区，pin 仅用于盘面布置。
"""

GEOMETRY = {
    'zones': 6,
    'span': 10,
    'capacity': 8,
    'block_bytes': 4,
    'logical_blocks': 64,
    'open_limit': 1,
    'active_limit': 3,
}

# 一个完整块的十六进制（block_bytes=4）。
BLOCK = 'ab12cd34'


def _hex(blocks: int) -> str:
    return BLOCK * blocks


def build_board_a(client) -> dict:
    """热点短写面：陈旧集中在 0 区。

    0/1/2 区写满；3 区写 4 块后关闭（tail 4）；
    L0..L3 覆盖写 pin 到 4 区，0 区变为 4 活 / 4 陈旧；5 区保持空区。
    """
    receipts = []
    receipts.append(client.append(0, _hex(8)))           # 0 区写满，自动结束
    receipts.append(client.append(8, _hex(8)))           # 1 区写满
    receipts.append(client.append(16, _hex(8)))          # 2 区写满
    receipts.append(client.append(24, _hex(4), zone=3))  # 3 区写 4 块
    receipts.append(client.close(3))                     # 关闭占位区
    receipts.append(client.append(0, _hex(4), zone=4))   # 热点覆盖落 4 区
    return {'board': 'A', 'build_receipts': receipts}


def build_board_b(client) -> dict:
    """指定区长写面：陈旧分散在 1、2 两个区。

    0/1/2 区写满；3 区写 4 块后关闭；
    L8..L10 与 L16 覆盖写 pin 到 4 区，
    1 区变为 5 活 / 3 陈旧，2 区变为 7 活 / 1 陈旧；5 区保持空区。
    """
    receipts = []
    receipts.append(client.append(0, _hex(8)))           # 0 区写满
    receipts.append(client.append(8, _hex(8)))           # 1 区写满
    receipts.append(client.append(16, _hex(8)))          # 2 区写满
    receipts.append(client.append(24, _hex(4), zone=3))  # 3 区写 4 块
    receipts.append(client.close(3))
    receipts.append(client.append(8, _hex(3), zone=4))   # 覆盖 L8..L10
    receipts.append(client.append(16, _hex(1), zone=4))  # 覆盖 L16
    return {'board': 'B', 'build_receipts': receipts}


BUILDERS = {'A': build_board_a, 'B': build_board_b}


def verify_board(layout: dict, board: str) -> list[str]:
    """用 layout 回执核对盘面构造结果，返回断言失败说明（空列表=通过）。"""
    problems = []
    totals = layout['totals']
    expected_totals = {'live': 28, 'stale': 4, 'tail': 16, 'stranded': 0}
    for key, value in expected_totals.items():
        if totals[key] != value:
            problems.append(f'{board} 总量 {key}={totals[key]}，期望 {value}')
    zones = {row['zone']: row for row in layout['zones']}
    if board == 'A':
        expected = {0: (4, 4, 'finished'), 1: (8, 0, 'finished'),
                    2: (8, 0, 'finished'), 3: (4, 0, 'closed'),
                    4: (4, 0, 'open')}
    else:
        expected = {0: (8, 0, 'finished'), 1: (5, 3, 'finished'),
                    2: (7, 1, 'finished'), 3: (4, 0, 'closed'),
                    4: (4, 0, 'open')}
    for index, (live, stale, phase) in expected.items():
        row = zones[index]
        if (row['live'], row['stale'], row['phase']) != (live, stale, phase):
            problems.append(f'{board} 区{index} 实际(活{row["live"]}/旧{row["stale"]}/'
                            f'{row["phase"]})，期望(活{live}/旧{stale}/{phase})')
    if zones[5]['phase'] != 'empty':
        problems.append(f'{board} 区5 应为空区，实际 {zones[5]["phase"]}')
    return problems

"""待发工作负载。

两类负载总写入块数相同（各 24 块、6 笔），对设备的容量压力一致，
区别在写形态：短写不指定区、跟随分配器；长写必须完整落在指定区。
"""

# 热点短写：6 笔 × 4 块，不指定区（zone=None）。
SHORT_LOAD = [
    {'id': 'S1', 'start': 32, 'blocks': 4, 'zone': None},
    {'id': 'S2', 'start': 36, 'blocks': 4, 'zone': None},
    {'id': 'S3', 'start': 40, 'blocks': 4, 'zone': None},
    {'id': 'S4', 'start': 44, 'blocks': 4, 'zone': None},
    {'id': 'S5', 'start': 48, 'blocks': 4, 'zone': None},
    {'id': 'S6', 'start': 52, 'blocks': 4, 'zone': None},
]

# 指定区长写：4 笔 5 块 + 2 笔 2 块 = 24 块，全部 pin 到固定区。
# 5 块的长写对“单区尾部连续性”敏感：起始盘面里 3 区 tail=4，
# 没有任何一个区能直接接住 5 块长写，这正是两种预留规则的分水岭。
LONG_LOAD = [
    {'id': 'L1', 'start': 32, 'blocks': 5, 'zone': 3},  # 3 区 tail 仅 4，必挡
    {'id': 'L2', 'start': 37, 'blocks': 5, 'zone': 4},  # 4 区 tail 仅 4，必挡
    {'id': 'L3', 'start': 42, 'blocks': 5, 'zone': 0},  # 满区，需整区整理复位
    {'id': 'L4', 'start': 47, 'blocks': 5, 'zone': 1},  # 满区，需整区整理复位
    {'id': 'L5', 'start': 52, 'blocks': 2, 'zone': 2},  # 满区，2 块仍需先回收
    {'id': 'L6', 'start': 54, 'blocks': 2, 'zone': 5},  # 空区，固定规则下正是保留区
]

LOADS = {'short': SHORT_LOAD, 'long': LONG_LOAD}

# 关键放行点换写：在指定序号的来单前，把下一笔换成“另一类合法写”再放行/复核。
# 选取的都是规则第一次被迫做“关区 / 整理 / 拒绝”决策的位置。
SWAP_POINTS = {
    ('A', 'short'): [1, 3],   # S2 前（开放额度关口）、S4 前（动态规则触发整理关口）
    ('A', 'long'): [1, 2],    # L2 前（首次整理关口）、L3 前（固定规则判死关口）
    ('B', 'short'): [1, 3],
    ('B', 'long'): [1, 3],    # L2 前（首次整理关口）、L4 前（几何碎片化关口）
}


def swapped_workload(load_name: str, point: int) -> list[dict]:
    """返回把 point 序号（0 基）那笔替换成另一类合法写后的待发序列。

    短写序列在该点插入一笔同块数的指定区长写；
    长写序列在该点插入一笔同块数的非指定短写。
    仅替换一笔，其余顺序不变，便于把差异归因到这一笔。
    """
    source = [dict(item) for item in LOADS[load_name]]
    original = source[point]
    if load_name == 'short':
        # 换成合法的指定区长写：pin 到 5 区（起始盘面的唯一空区，
        # 固定规则下它恰是保留区——这条换写专门检验规则级硬边界）。
        replacement = {'id': f"{original['id']}->L", 'start': original['start'],
                       'blocks': original['blocks'], 'zone': 5}
    else:
        replacement = {'id': f"{original['id']}->S", 'start': original['start'],
                       'blocks': original['blocks'], 'zone': None}
    source[point] = replacement
    return source

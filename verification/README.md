# 独立验收（verification）

对风阶做“维护者视角”的验收：只走真实 HTTP 入口，用**第二份独立实现的模型**
判断每条命令与每份物理状态，不复用 `windstep` 的业务代码（仅用它的
`server.make_server` 起服务、`http_surface.Handler` 静音访问日志）。

## 一条命令

```sh
python3 -m verification all --output verify.json
```

退出码 0 表示全部通过；`verify.json` 是完整报告，含可重放轨迹。

单独场景：`python3 -m verification split`、`python3 -m verification long`。
`--replay` 可单独重放任一次输出并定位首次偏离：

```sh
python3 -m verification --replay verify.json --branch closed
```

## 场景

### `split` — 读回相同、物理不同的两条历史

小设备几何：3 区，跨度 4，容量 3，逻辑长 18，开放额度 1，活跃额度 2。

两条历史共用前缀：`append(0, 2 块)` 后，一个把 0 区**关闭**，一个把 0 区**提前结束**；
再写 1 区并关闭。此时两条历史的逻辑读回逐块相同（相同字节、相同落址）。

随后比较：

1. **物理分类**：关闭区的 `stranded=0, tail=1`，结束区 `stranded=1, tail=0`；
   设备活跃额度分别是 2 和 1。区图、区明细与整理预览都能给出差异。
2. **指向空区的下一笔**（`append(zone=2)`）由独立模型按**当时的活跃额度**判定，
   不看读回是否相同：关闭收尾预期 `refused:active_limit`，提前结束预期 `accepted`。
   实现在两者上都与预期一致。
3. **重启**：两种历史各重启一次，重启前后布局、区明细、日志与读回完全一致。
4. **整理与复位**：关闭分支 `trim(2)` → `reset(1)` → `clean(0)` → `trim(0)`；
   结束分支 `clean(0)` → `trim(0)` → `trim(2)` → `reset(1)`；随后再重启。
   两分支的源区 0 与区 1 代次都推进到 1，源区 0 的物理块被清空，
   且两台设备重启后的空间分类仍满足守恒。
   （`reset(1)` 前必须先释放 1 区里的逻辑块；长轨迹里 `reset-live-refused`
   专门验证了仍有活映射时 `reset` 被拒为 `live_data`。）
5. **被拒命令仅追加日志**：分支里各有一笔被拒（`active_limit` 与 `no_tail`）。
   验收逐笔确认：介质修订不变、布局与区明细不变，日志恰好新增一条 `refused`，
   且该条记录的修订号是拒绝前的值。
6. **整理目的区**也体现收尾差异：关闭分支复用 0 区剩余尾部，结束分支落到空区 2。

### `long` — 跨 5 个区的长轨迹

几何：5 区，跨度 6，容量 4，逻辑长 32，开放额度 1，活跃额度 3，共约 280 个 HTTP 交换。

覆盖：写满整区、指定区写入、关闭、提前结束、开放额度拒绝、活跃额度拒绝、
闭区与空区混合选址、释放、覆盖成真实零块、两处重启、整理预览后写入导致旧令牌
失效、重新预览后整理成功、复位、拒绝复位（仍有活映射）、重开与再次关闭、
写满后指定区 `no_tail`、跨多区继续写入。

每次命令后验收都重新读取 layout、每个区的物理块、整段逻辑读回和日志增量，
并与独立模型逐项比较；长轨迹结束时还检查：

- 每个区 `live+stale=pointer` 且 `live+stale+tail+stranded=capacity`；
- 设备总量 `live+stale+tail+stranded+gap = 区数×跨度`；
- 空、开放、关闭、已结束四种区态都曾出现；
- 至少两次重启、至少三种关键拒绝，并被拒命令确实只追加日志；
- 至少一个区代次推进到 1。

## 小设备命令组合能给出的完整保证

报告里的 `guarantees` 与 `minimal_combinations` 把这一点写成可核对的条目：

| 目标 | 需要的命令组合 | 需要看的证据 |
| --- | --- | --- |
| 区分读回相同的关闭/提前结束 | `append` + `close`/`finish` + `append` + `layout`/`zone` + `plan` | `phase`、`stranded`、`active`、整理目的区 |
| 判定指向空区的下一笔 | 先 `layout` 取当时 `active`/`active_limit`，再 `append(zone=空区)` | 拒绝原因或接受回执 |
| 证明被拒命令只追加日志 | 拒绝前后 `layout`/`zone` + `journal?after=` | 修订与物理块不变，日志多一条 `refused` |
| 观察整理/复位后代次与分类 | `clean` 或 `reset` + `restart` + `layout`/`zone` | `generation` 增加、源区 `blocks` 清空、重启前后一致 |

只读 `read` **不能**区分这两种历史：验收在两条分支上断言了读回相同，
然后再用上面的组合区分。

## 分歧输出与单独重放

报告轨迹记录每次请求（方法、路径模板 `$DEVICE`、请求体、原始响应）。
发现分歧时报告给出：

```json
{"step": 61, "action": "plan", "label": "区 0 整理计划",
 "request": {"method": "GET", "path": "..."},
 "expected": {...}, "actual": {...}, "next": "python3 -m verification --replay <报告>"}
```

报告顶层同时写入可重放的分支轨迹 `trail`：`split` 有 `closed` / `finished` 两支，
`long` 为单支；请求里的设备 ID 以 `$DEVICE` 占位。

`--replay` 在全新临时介质上重放同一请求序列，逐步比对**记录的原始响应**：

- 所有步都能复现：输出 `first_recorded_divergence`（首次背离模型的那一步，
  带该步的请求体），维护者可直接从该步重放。
- 中途某步无法复现：输出 `mismatch.step`，说明首次偏离已经移动，原报告不足以定位。

已用两次注入式回归验证过这条路径：

- 把 `windstep/allocator.py` 的候选顺序改成“先关闭再开放”，`split` 在步骤 61
  报“区 0 整理计划”分歧，`--replay` 独立复现到同一步；
- 去掉 `windstep/cleaning.py` 的令牌比对，`long` 在步骤 130 报 `clean` 状态码分歧，
  `--replay` 复现到同一步并显示该笔旧的预览令牌被错误接受。

两次改动都已还原，仓库源码未被验收改动。

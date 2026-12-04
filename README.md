# 风阶 · 分区块存储

风阶是一个可写入、检查和整理模拟分区块设备的工作台。使用原生 HTML、CSS、JavaScript 和 Python。每个设备的数据、映射和操作记录一起保存在一个本地 SQLite 文件。

## 启动

需要 Python 3.11 或以上，以及 Python 自带的 SQLite 3.35 或以上。无需安装第三方包。进入项目根目录运行：

```sh
python3 -m windstep
```

浏览器打开 `http://127.0.0.1:8936/`，用默认几何创建设备。`--port` 可切换回环端口，`--state` 可指定介质文件，默认文件是 `.windstep/windstep-media.sqlite3`。重启后复用同一路径可继续访问已有设备。示例不读写默认介质文件。

## 首次操作

1. 追加 `a1a2a3a400000000` 到逻辑块 `0`。默认几何下这是两个块，第二个是可读取的真实零块。
2. 读 `0` 起的三个块，在结果中比较零块与空洞。再从 `0` 追加 `a5a6a7a8`，查看区图中的陈旧块与新地址。
3. 选择 0 区并结束，再预览整理。查看搬运位置和净可追加槽的变化，确认后执行整理。
4. 重新读取原来的逻辑范围，通过区图和命令日志核对新落址与修订。

区图中，选中区按真实物理偏移排列。其他区按类别展示槽位数量，可逐一选择检查实际排列。可追加槽是当前介质的尾部总量，单次写入可用的槽位仍受开放、活跃和指定区条件限制。

## HTTP

设备列表和创建使用 `GET` / `POST /api/windstep/devices`。下面的相对路由以 `/api/windstep/devices/<id>/` 为前缀：

| 方法与入口 | 输入 | 输出 |
| --- | --- | --- |
| `POST append` | `start`、连续十六进制 `hex`、可选 `zone` | 各逻辑块落点，最多 48 块 |
| `GET read` | `start`、`count` | 逻辑地址顺序、字节或空洞，最多 256 块 |
| `POST trim` | `start`、`count` | 本次解除的逻辑地址 |
| `POST copy` | 见“批量复制” | 每目的段的共享/空洞/清除计数与逐块落点 |
| `POST close` / `finish` / `reset` | `zone` | 区状态动作回执 |
| `GET layout` | 可选 `zone` | 几何、计量、区列表及同修订的选中区明细 |
| `GET zone` | `zone` | 物理块、当前逻辑引用列表和区代次 |
| `GET plan` | `zone` | 单区整理可行性、搬运表和确认令牌 |
| `POST clean` | `zone`、`token` | 实际写入的物理块数、改指引用数、净可追加槽变化、源区新代次 |
| `GET journal` | 可选 `after`、`limit` | 按序返回操作回执和下一游标 |

`POST` 请求体须为 JSON。创建设备接收 `name` 和 `geometry`。几何需提供 `zones`、`span`、`capacity`、`block_bytes`、`logical_blocks`、`open_limit` 和 `active_limit`。变更请求回执含 `revision` 和 `seq`。设备内已接收但被拒绝的命令也保留在日志。读取结果用 `hex: null` 表示空洞。

## 批量复制（故障回放留副本）

`POST /api/windstep/devices/<id>/copy` 在一个设备级事务内成批复制逻辑范围，采用**物理块共享 + 写时复制**：

- 最常用形态是一个来源段复制到几十个目的起始块：`{"start": 0, "count": 4, "destinations": [8, 12, 16]}`。`destinations` 也接受 `dest_starts` / `targets` 别名，元素可为整数或 `{"start": n, "count": n}`。
- 多任务形态：`{"copies": [{"start": 0, "count": 4, "dest": 8}, {"source": {"start": 0, "count": 4}, "dest": {"start": 12}}]}`，任务项也支持 `source_start/source_count/dest_start` 扁平字段或 `[来源起, 块数, 目的起]` 数组。入口别名 `clone`、`replicate` 等价。
- 所有来源按**本批开始时**的事务视图快照读取，全部来源快照完成后才应用目的段；因此目的段与来源段交叉覆盖时不会发生批内级联。
- 各目的段（半开区间）必须彼此不重叠，重叠返回 `400 {"code":"overlap"}`；目的段允许与来源段交叉覆盖。长度不一致、越界、空列表等返回 `400 argument/range`。
- 来源块已映射时，目的地址直接指向**同一个物理块**（不分配槽、不写数据），所以盘面没有可追加槽时仍能复制几十份；来源是空洞时，删除目的段对应地址的既有映射——复制来的空洞会清掉原目的块。
- 真正的全零块是带 `00…00` 字节负载的物理块，共享后读取仍返回原零字节，与 `hex: null` 空洞严格区分。
- 批次提交后，每个逻辑地址仍独立：对副本 `append` 覆盖会写新物理块并只改该地址（写时复制），`trim` 只删一条引用；共享物理块在仍有引用时保持有效。
- 整理按**去重物理块**搬运：一个被多个地址引用的物理块只写一次，随后把全部逻辑引用改指新落点。整理回执的 `moved` / `physical_written` 是实际写入的物理块数，`references` 是改指的逻辑引用数；`GET zone` 每个物理槽带 `references` 地址列表，`GET layout` 的 `totals.live/stale/grains` 按物理实占统计，`totals.references/refs/shared` 统计逻辑引用与共享块。

仓内完整回放脚本（独立临时介质、真实 HTTP 服务、覆盖服务重启）：

```sh
python3 -m examples.copy_replay
```

它用默认风格几何重现：零块与空洞的区别、30 份副本在 24 槽写满（`tail=0`）后共享复制、空洞清掉 7 个原目的映射、交叉覆盖快照（`[0,2)`→`[1,3)` 不级联）、重叠拒绝；重启后先复位只剩陈旧块的 1 区腾出写入区，覆写副本 LBA 8，再整理 0 区（3 个物理块承载 92 个引用，实际写 3 块、改指 92 个地址），最后核对全部引用、区图与物理实占，并演示原件/副本各自覆盖与释放。精简断言版同时内置在 `python3 -m examples.media_walk copy`。

Python 进程内也可直接调用同一操作：`from windstep.commands import apply; apply(db, device_id, 'copy', body)`，或核心函数 `windstep.copying.copy_ranges(conn, device, raw)`（与其它命令动作同签名）。

## 工作流验证

```sh
python3 -m compileall -q windstep examples
python3 -m examples.media_walk
python3 -m examples.copy_replay
```

样例用独立临时介质启动服务，经 HTTP 读取数据和确认结果，并覆盖服务重启。`media_walk` 含 provision、append、read、trim、close、finish、reset、clean-plan、clean-commit、layout、account、journal 与 copy 共 13 个工作流；`copy_replay` 是故障回放批量复制的完整场景。工作流名称见 `.project-runtime.json`。自动化测试套件暂缓。

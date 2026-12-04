# 风阶 · 分区块存储

风阶是一个可写入、检查和整理模拟分区块设备的工作台。使用原生 HTML、CSS、JavaScript 和 Python。每个设备的数据、映射和操作记录一起保存在一个本地 SQLite 文件。

## 启动

需要 Python 3.11 或以上，以及 Python 自带的 SQLite 3.35 或以上。无需安装第三方包。进入项目根目录运行：

```sh
python3 -m windstep
```

浏览器打开 `http://127.0.0.1:8936/`，用默认几何创建设备。`--port` 可切换回环端口，`--state` 可指定介质文件，默认文件是 `.windstep/windstep-media.sqlite3`。重启后复用同一路径可继续访问已有设备。`--inspection-max-pages`（默认 240）限制每个设备保留的巡检页快照数，`--inspection-ttl`（默认 604800 秒）设置巡检有效期；达到上限时按“已结束未置顶页 → 最旧查看的活跃未置顶页”顺序回收，每次回收都在 `retention_events` 留痕并保留被回收页的快照摘要。示例不读写默认介质文件。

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
| `POST close` / `finish` / `reset` | `zone` | 区状态动作回执 |
| `GET layout` | 可选 `zone` | 几何、计量、区列表及同修订的选中区明细 |
| `GET zone` | `zone` | 物理块、当前逻辑引用和区代次 |
| `GET plan` | `zone` | 单区整理可行性、搬运表和确认令牌 |
| `POST clean` | `zone`、`token` | 搬运数、净可追加槽变化、源区新代次 |
| `GET journal` | 可选 `after`、`limit` | 按序返回操作回执和下一游标 |
| `GET zone-page` | `zone`、`page`、`size` | 单区物理明细的实时分页：固定槽窗（覆盖容量槽），返回每槽代次、字节与当前引用及总页数 |
| `POST inspections` | `viewer`、`zone`，可选 `title`、`page_size`、`ttl_seconds` | 创建巡检单（归属值班员、区、每页槽数），返回单与保留台账摘要 |
| `GET inspections` | 可选 `viewer`、`status`、`limit` | 巡检单列表（含各单已冻结页）与保留台账、回收记录 |
| `GET inspections/retention` | — | 承诺范围台账：上限、已用页数、各巡检与页、最近回收事件 |
| `GET inspections/<id>` | — | 巡检单与已冻结页索引 |
| `POST inspections/<id>/page` | `index` | 首次查看冻结该页当时字节与引用；重复提交为幂等重开，不改写快照；返回当前对照 |
| `GET inspections/<id>/page` | `index` | 重开已冻结页：原快照（含哈希完整性）+ 逐槽现状判定 |
| `POST inspections/<id>/close` | 空 JSON | 结束巡检（页仍在保留期内可复核，且成为上限回收优先项） |
| `POST inspections/<id>/pin` | `pinned` 布尔 | 置顶/取消置顶；置顶页不参与保留上限回收 |

`POST` 请求体须为 JSON。创建设备接收 `name` 和 `geometry`。几何需提供 `zones`、`span`、`capacity`、`block_bytes`、`logical_blocks`、`open_limit` 和 `active_limit`。变更请求回执含 `revision` 和 `seq`。设备内已接收但被拒绝的命令也保留在日志。读取结果用 `hex: null` 表示空洞。

## 巡检分页续查

单区物理明细按固定槽窗分页（每页 `size` 个容量槽，页号从 0 开始；物理地址仍是 `区号 × span + 槽位`）。工作台区明细下方有上一页/下一页、每页槽数和“记入当前巡检页”。

巡检（inspection）是跨班次的只读复核单元，绑定一个工作区、一个区和固定页宽：

- **冻结**：首次查看某页时，把窗内每个槽在当时区代次下的字节、`first_logical` 与逻辑引用写入 `inspection_pages`，并用 SHA-256 摘要校验完整性。快照随介质 SQLite 持久化，服务重启后仍可重开。
- **对照**：重开同一页时按槽位坐标取当前状态，逐槽给出判定：`unchanged`（字节与引用都没变）、`reference_lost`（同代同槽字节仍在，仅逻辑引用消失，对应释放或覆盖后旧块变陈旧）、`reused_new_generation`（区已复位且同址写入新一代）、`reset_empty`（已复位但同址尚未重写）、`appended_same_generation`（快照时为空、同代后续写入）等。
- **续查**：一张巡检单可逐页累积；卡片上“继续续查”会把区明细翻到该单下一未冻结页。多个值班员可对同一区各开巡检，同一值班员也可对不同大区并行开单；列表与台账按设备返回全部巡检。
- **保留承诺**：每个设备的冻结页计入 `--inspection-max-pages` 预算，巡检有 `--inspection-ttl` 有效期。到期巡检整单过期并回收页（接口返回 410 `inspection_expired`）；超上限时回收最旧的未置顶页（接口对被回收页返回 410 `page_reclaimed`），每次回收在 `GET inspections/retention` 的事件里保留受影响页的窗口、值班员和快照摘要。置顶巡检的页不参与上限回收；若剩余页全置顶仍超预算，新页接纳返回 409 `retention_full` 且事务回滚。
- 巡检过期或页被回收不影响普通实时分页（`zone-page` 与区图照常），可立即开始新的实时查看与新巡检。

## 巡检演示

```sh
python3 -m examples.inspection_walk
```

该样例在独立临时介质上启动真实 HTTP 服务，依次核验：布置跨页场景 → 甲班巡检冻结 P0/P1/P2 → 一笔跨页覆盖后重开旧页看到“仅丢引用”和新落点页的“同代新写入” → 释放引用、保护式复位、同址写入新一代后同一页改判“复位并同址写入新一代”且快照字节不变 → 重启服务后复核 → 乙/丙/丁多人同区与多区巡检并把保留上限设为 8，实际触发回收、核对台账中剩余巡检/页与被回收的 A/P0 事件 → 并发只读 → 2 秒 TTL 下巡检过期回收 → 过期后实时分页与新巡检立即可用。也可用 `python3 examples/inspection_walk.py --state /path/to/media.sqlite3` 复用指定介质。

## 工作流验证

```sh
python3 -m compileall -q windstep examples
python3 -m examples.media_walk
python3 -m examples.inspection_walk
```

样例用独立临时介质启动服务，经 HTTP 读取数据和确认结果，并覆盖服务重启。工作流名称见 `.project-runtime.json`。自动化测试套件暂缓。

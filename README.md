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
| `POST read-credential` | `start`、`count`、可选 `ttl`（秒，1–604800，默认 3600） | 同 `read` 的块序列，以及持久化读时凭据（`credential.id`、签发/到期时刻、剩余秒） |
| `POST conditional-release` | `credential` 凭据 ID（兼容字段 `token`；入口别名 `conditional-trim`、`guarded-trim`） | `released`、`clean_addresses`、逐址 `conflicts`、合并后的 `conflict_segments` 与 `summary` |
| `GET release-state` | 无 | 各凭据的到期与评估状态，以及逻辑身份行、事件账本和热点/单次负载计量 |
| `POST close` / `finish` / `reset` | `zone` | 区状态动作回执 |
| `GET layout` | 可选 `zone` | 几何、计量、区列表及同修订的选中区明细 |
| `GET zone` | `zone` | 物理块、当前逻辑引用和区代次 |
| `GET plan` | `zone` | 单区整理可行性、搬运表和确认令牌 |
| `POST clean` | `zone`、`token` | 搬运数、净可追加槽变化、源区新代次 |
| `GET journal` | 可选 `after`、`limit` | 按序返回操作回执和下一游标 |

`POST` 请求体须为 JSON。创建设备接收 `name` 和 `geometry`。几何需提供 `zones`、`span`、`capacity`、`block_bytes`、`logical_blocks`、`open_limit` 和 `active_limit`。变更请求回执含 `revision` 和 `seq`。设备内已接收但被拒绝的命令也保留在日志。读取结果用 `hex: null` 表示空洞。

## 交班条件释放（读时身份确认）

批处理可以先读一段逻辑范围并通过 `read-credential` 取得读时凭据；凭据把范围内每个地址在读时刻的客户变更版本、事件游标和字节指纹快照在介质 SQLite 中，服务重启后仍可使用，直到 `expires_at`（`ttl` 到期）。交班时调用 `conditional-release`：

- 身份版本与读时一致的地址，说明读后没有客户写入或释放，按凭据解除映射，列入 `released`；这些解除本身不推进身份。
- 版本不一致的地址一律判为冲突：客户写入（含写回相同字节）和客户释放（含空洞经写入再释放回到空洞）都会推进每地址单调版本；整理只切换物理落位，不经过客户写入路径，因此不推进版本。
- 冲突地址按逻辑顺序合并成连续冲突段 `conflict_segments`（`start`/`end`/`count`/`addresses`/逐址原因），不自动释放；调用方按段 `read` 重读后再用普通 `trim` 处理。原因码包括 `rewrite_same_bytes`、`content_changed`、`hole_cycle`、`released_after_read`、`written_and_released`。
- 过期凭据返回 `409 credential_expired`，未知凭据返回 `404 credential_missing`。`GET release-state` 给出凭据剩余有效期，以及判定状态占用：每地址一行 `logical_identity`、每条客户变更一行 `logical_events`，并按热点（≥2 次变更）、单次（恰好 1 次）、未触碰（0 次）分组计数。

旧调用方的 `GET read` 与 `POST trim` 语义和回执保持不变；新机制只是在同一介质上增加身份账本与凭据入口。

## 工作流验证

```sh
python3 -m compileall -q windstep examples
python3 -m examples.media_walk
python3 -m examples.media_walk conditional-release
python3 -m examples.shift_release
```

样例用独立临时介质启动服务，经 HTTP 读取数据和确认结果，并覆盖服务重启。`conditional-release` 走查在默认几何上穿插整理换址、同字节覆写和空洞往返三类变化；`examples.shift_release` 完整复现交班场景：签发长有效期凭据后穿插三种变化、在同一次条件释放前重启服务、按返回冲突段重读并以普通释放处理、核对老 `trim` 行为、演示 1 秒凭据过期拒绝，以及热点/单次两种负载的判定状态计量。工作流名称见 `.project-runtime.json`。自动化测试套件暂缓。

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
| `POST close` / `finish` / `reset` | `zone` | 区状态动作回执 |
| `GET layout` | 可选 `zone` | 几何、计量、区列表及同修订的选中区明细 |
| `GET zone` | `zone` | 物理块、当前逻辑引用和区代次 |
| `GET plan` | `zone` | 单区整理可行性、搬运表和确认令牌 |
| `POST clean` | `zone`、`token` | 搬运数、净可追加槽变化、源区新代次 |
| `GET journal` | 可选 `after`、`limit` | 按序返回操作回执和下一游标 |

`POST` 请求体须为 JSON。创建设备接收 `name` 和 `geometry`。几何需提供 `zones`、`span`、`capacity`、`block_bytes`、`logical_blocks`、`open_limit` 和 `active_limit`。变更请求回执含 `revision` 和 `seq`。设备内已接收但被拒绝的命令也保留在日志。读取结果用 `hex: null` 表示空洞。

## 工作流验证

```sh
python3 -m compileall -q windstep examples
python3 -m examples.media_walk
```

独立验收（真实 HTTP 入口 + 第二实现模型，含可重放轨迹）：

```sh
python3 -m verification all --output verify.json
python3 -m verification --replay verify.json --branch closed
```

细节见 `verification/README.md`。

样例用独立临时介质启动服务，经 HTTP 读取数据和确认结果，并覆盖服务重启。工作流名称见 `.project-runtime.json`。自动化测试套件暂缓。

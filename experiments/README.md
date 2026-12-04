# 整理预留规则演练包

对照值班手册 `docs/oncall_reserve_rules.md` 的可复跑实验。只使用风阶既有 HTTP 命令，
在临时介质上起真实服务回放，所有放行/阻塞结论以服务端回执为准。

## 结构

| 文件 | 职责 |
| --- | --- |
| `client.py` | 风阶 HTTP 薄客户端，每个方法对应一个既有入口，原样保留回执 |
| `boards.py` | 两组陈旧比例相同（12.5%）、几何分布不同的起始盘面与 layout 核对 |
| `workloads.py` | 热点短写 / 指定区长写两条待发序列，以及关键放行点换写构造 |
| `policies.py` | 固定空区、动态尾部两种预留规则的策略引擎（只决定发什么命令） |
| `verify.py` | 回执↔挡停↔journal↔搬运量对账，及全局/换写不变量，失败即抛错 |
| `digest.py` | 从轨迹生成手册用 Markdown 汇总 |
| `runner.py` | 演练入口：20 个独立回放 + 构造核对 + 对账 + 落盘 |

## 运行

```sh
python3 -m experiments.reserve_replay.runner
```

产物：

- `output/reserve_replay_trace.json`：全部逐条命令回执（状态码、修订号、拒绝原因、plan/clean 明细）。
- `output/reserve_replay_digest.md`：面向值班员的表格化汇总。

任一构造核对或回执对账失败，进程以非零码退出。

## 设计约束（与手册一致）

- 两种规则都**禁止 finish 仍要写的区**脱困；只允许关闭无当批写入需求的占位开放区。
- 固定规则的保留区不接任何业务写；策略级挡停 `reserve_guarded` 必须伴随一条真实
  `plan` 观察回执取证，不产生伪设备写。
- 引擎不预判设备结果：每个放行/阻塞都由真实 append 409/200 回执确认，
  引擎只在被拒后按规则选择 close/plan/clean 脱困动作。

# 磨损观测交接演练

用风阶公开 HTTP 接口构造“公开交接材料一致、缺口内实际磨损不同”的两条合法
操作史，并留下接班人可逐区复核的交接件。设计与结论见
[`HANDOFF.md`](HANDOFF.md)。

## 文件

| 文件 | 作用 |
| --- | --- |
| `drill.py` | 在独立临时介质启动真实 HTTP 服务，跑两条分支并导出全部材料 |
| `verify.py` | 只读导出材料，独立重算保证区间并核对真值与补采收紧效果 |
| `HANDOFF.md` | 逐区交接说明：口径、保证与假设、操作史、补采建议、复核步骤 |
| `handoff_materials/` | 一次已生成的完整材料包（可删除后用 drill 重新生成） |

## 运行

```sh
# 生成新材料（默认输出到 wear_handoff/）
python3 -m examples.wear_drill.drill --out /tmp/wear_handoff
# 复核仓库内随附材料
python3 -m examples.wear_drill.verify examples/wear_drill/handoff_materials
```

两个脚本都只依赖标准库与风阶本身；`verify.py` 不导入 `drill.py`，区间推导
独立实现，避免“用生成逻辑自证”。

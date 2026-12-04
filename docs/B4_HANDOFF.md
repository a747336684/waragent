# B4 Handoff · relations-ledger

## 结论

B3 已在输入基线完成；本提交是 B4 `relations-ledger`，不是重做 B3。下一提交才是 B5 `civ-step2-closeout`。

## 已交付

- 历史账正式模型、确定性 ID、对偶键一致性、PROMISE 限期约束。
- 守诺 / 毁约结清；毁约反向 GRUDGE + 唯一的下一回合国内稳定欠账。
- 年率衰减、读取时归档、超阈只告警且永不删除。
- AFTERMATH ② 的宣战 / 援战 / 控制权变化记账与战事类遗产接线。
- 财政零历史账；军务 / 内政各一布尔；外务前 N 条 + 剩余数；君主逐国摘要。
- 五席提示词与固定五段纪要（历史账变动进第 4 段，最多两行）。
- `classical/ledger.yaml` 结构落地，产品数值全 `~`；数值化 fixture 单独存放。

## 验证

- 全部后端测试（四个互斥分组完整覆盖）：`pass=1099 fail=0 skip=3`
- B4 目标契约：`pass=118 fail=0 skip=0`
- 提示词 smoke：通过；外务 2496 token，君主 4788 token，`CIV_HEADROOM=1212`
- `compileall`：通过

## 边界审计

下列冻结文件 SHA-256 与 B3 输入基线一致：

- `backend/app/engine/turn_orchestrator.py`
- `backend/app/engine/diplomacy.py`
- `backend/app/engine/trust_policy.py`

新代码未 import 禁用的 economy / scoring / mobilization / population / construction / trade 引擎模块；规则包未出现 `DIPLOMATIC_ACCEPTANCE` 或 `STABILITY_DRIFT`。

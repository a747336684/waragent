# 数值压力长局完整提示 10000 预算审计（2026-08-27）

## 最终结论

按发行方要求，本轮新增的提示压缩实现已全部撤除。君主提示正文恢复到 D-225：合法动作继续逐动作列出完整目标，御前奏报逐字包含四席正文，不存在合并目标集、缩短叙述、最低保留字符数或 `compacted_sections`。

君主单消息硬预算直接由 6000 提到 10000。4 国 × 30 回合长字段全管线双跑均通过：每跑 600 条逻辑席位记录、31 张快照、600 次模型替身传输、0 问题调用；120/120 君主提示使用原始合法动作排版，120/120 保留完整四席叙述；最大实际提示估算 6640/10000。

## 原运行审计

- 模拟 ID：`d30cabc4-575b-4231-979d-0602f0781864`。
- 原运行成功提交到 T15，没有完成 T30。
- 错误日志明确写明本进程没有记录到回合事务失败或回滚，不能虚构“T16 崩溃”根因。
- 300 个 T1–T15 逻辑席位位置只有 277 份模型回复：四臣各 60，君主 37。
- 缺少的 23 份君主回复均因调用前 `PROMPT_BUDGET_EXCEEDED`，最大旧提示记录为 6760/6000。
- 另有 16 次程序先宣告不可负担 `FORTIFY`，随后以 `INSUFFICIENT_RESOURCES` 修复。

旧诊断导出的 131 条记录精确分为：

```text
23 条君主提示失败
+ 16 条真实资源修复
+ 92 条被共享君主降级命令错误牵连的成功大臣记录
= 131 条展示记录
```

重新逐块分类没有第四类错误。277 份模型输出全部具有完整 `<MEMO>` 或 `<DECISION>` 标签；四类叙述字段超限为 0，U+FFFD 为 0。输入 token 最小 1006、中位 1371、P95 3962、最大 4125；总模型延迟约 7090.9 秒，平均 25.6 秒。

## 提示正文恢复证明

当前 `backend/app/agents/prompt_builder.py` 与供应的 D-225 基线 `b7e7094` 做 AST 字符串常量比较：

```text
PROMPT_STRING_LITERALS_IDENTICAL True
ADDED_STRINGS []
REMOVED_STRINGS []
```

并确认以下新增符号均不存在：

```text
compacted_sections
_render_legal_actions_compact
_compact_court_memos_block
COURT_MEMO_COMPACT_MIN_TEXT_CHARS
```

因此角色文本、输出协议、仪表盘、合法动作说明、投入区间、封锁路线、宣战前置、四席奏报和末尾提醒均与改动前版本一致。仅预算常量、核算方式和接纳阈值改变。

D-225 原有的 MEMORY 3 / CHANGES 5 / RELATIONS 1 裁剪下限仍保留；它们属于改动前契约，恢复原版不能擅自删除。

## 直接提高预算时新暴露的问题

### 1. 旧 `COURT_MEMOS=2200` 会绕过新总预算

第一次只把 `TOTAL_BUDGET` 改成 10000 并恢复原文后，30 回合探针仍产生 120/120 君主降级。数据库取证显示：

- 合法长字段四席全文为 2267–2413 tokens；
- 旧独立分段墙为 2200；
- 当时总提示仅约 6230–6628/10000；
- 120 条失败全部是 `COURT_MEMOS > 2200`，没有其他非完成调用。

修复：`COURT_MEMOS_BUDGET = TOTAL_BUDGET`。该修改只接纳全文，不改写一个字符。

### 2. `LEGAL_ACTIONS=1500` 存在同类潜在故障

真实 T1–T15 日志里的完整合法动作段已达到 1326/1500，只剩 174 tokens；地图目标、路线或待响应提议继续增长即可在总量远低于 10000 时独立降级。

修复：`SECTION_BUDGETS["LEGAL_ACTIONS"] = TOTAL_BUDGET`。原始逐动作、逐目标排版保持不变，最终仍由 10000 总墙约束。

### 3. 未发现新的第四类原日志错误

对 131 个导出块和 277 份原始回复重新解析后，除 23 个提示失败、16 个资源修复与 92 个错误归属记录外，没有其他解析、结构、编码或回合事务错误证据。

运维注意：10000 是内部输入硬墙，不是模型供应商的上下文承诺。当前原运行模型为 `gpt-5.4`；若更换自建或小上下文代理，必须确保上下文窗口可同时容纳最多 10000 输入和配置的输出额度。

## 保留的非压缩修复

### FORTIFY 可负担性

提示候选与判官合法值共同调用 `agents/action_costs.py` 的同一公式：

```text
fortify_cost_base × (fortification_level + 1)
```

当下付不起的地区或格不再宣告为合法值；刚好够钱仍可用，差 1 金币时不显示。手工提交本国未满级但付不起的目标仍准确返回 `INSUFFICIENT_RESOURCES`。

### 诊断所有权

共享冻结命令的降级只归 `MONARCH` 或旧 `seat=None` 单领袖记录所有。大臣自己的解析、校验和修复问题仍独立保留，但成功大臣不会继承君主错误。

## 最终复验

| 项目 | 结果 |
|---|---:|
| 后端全量 | 1240 pass / 0 fail / 3 dependency skips |
| B5 跨层门禁 | GO，13/13 PASS |
| 前端 Node/tsx | 96 pass / 0 fail |
| 提示编码 | 30 个生产文件、12 份实渲提示、U+FFFD 0，PASS |
| 常规君主 smoke | 4791/10000；余量 5209 |
| 完成回合 | 30 |
| 每跑快照 | 31（T0–T30） |
| 每跑逻辑席位记录 | 600 |
| 每跑传输 | 600 |
| 问题调用 | 0 |
| 提示预算错误 | 0 |
| 资源不足错误 | 0 |
| 原始合法动作排版 | 120/120 |
| 完整四席叙述 | 120/120 |
| 最大实际君主提示 | 6640/10000 |
| 双跑确定性 | PASS |
| 终局摘要 SHA-256 | `dcfb059679a61cae9ce7a0e25260ad146c2a3509af1b23c5b736065c99c0390d` |

3 个 skip 仍是当前沙箱缺 FastAPI/Hypothesis 的依赖门控。正式前端 typecheck 因环境缺项目本地 `@types/node` 未完成；本轮没有修改前端源码，且前端可执行测试 96/96 通过。

## 复验命令

```bash
python scripts/numeric_stress_probe.py
python scripts/numeric_stress_runtime_probe.py --runs 2
python backend/tools/run_tests.py
python scripts/court_b5_release_gate.py
python backend/tools/audit_prompt_encoding.py
python backend/tools/smoke_seat_prompt.py
```

确定性替身复验的是引擎、协议、预算、事务和完整提示传递，不代替付费模型的战略质量评测。外部模型实跑仍应保存模型输入、输出和错误日志，以便继续比较 T16–T30 的策略表现。

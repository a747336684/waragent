# D-215…D-219 逐章规范—实现—测试矩阵

> 审核口径：冻结契约逐条拆分，生产实现与可执行回归必须同时存在；“只有字段/只有测试/只有文档”均不算完成。

## D-215 · 终局朝愿

| 规范项 | 生产文件 | 验证 | 状态 |
|---|---|---|---|
| 中立 `ReignGoalResult` 七字段 | `domain/civ.py` | `test_civ_d215_d218.py` DTO/快照 | PASS |
| 仅终局判定四类 metric，幂等 | `domain/legacy_policy.py` | 四 metric、非终局、值变后幂等 | PASS |
| 同步 `ReignGoal.fulfilled` 与 world 结果 | `domain/world.py`、`persistence/snapshots.py` | round-trip | PASS |
| 计分只附元数据，不改算式 | `engine/scoring.py` | 分数前后相等、榜单元数据 | PASS |
| AFTERMATH→纪要固定第 4 段 | `engine/civ_court_hooks.py`、`engine/court_minutes.py` | 实际钩子桥、五段计数 | PASS |
| God/自有可见与前端 pending/终局区分 | `api/_projections.py`、`frontend/src/**` | 后端过滤 + 前端归一化/脚手架 | PASS |

## D-216 · 命令式封锁

| 规范项 | 生产文件 | 验证 | 状态 |
|---|---|---|---|
| `BLOCKADE` 命令在 COMBAT 写 route-bound mark | `engine/hexwar.py`、`domain/civ.py` | real command T | PASS |
| 有效/无效事件，不扩 `ValidationCode` | `engine/hexwar.py` | applied + stale no-effect + 枚举 16 | PASS |
| UPKEEP 只吃 T−1、同 route，重检战/路/邻军 | `engine/trade.py` | T+1 block、陈旧/过期拒绝 | PASS |
| 无续命自动开放，普通驻军不自动封锁 | `engine/trade.py` | T+2 open 且敌军仍在 | PASS |
| 目标投影只给可执行目标 | `domain/civ.py`、前端 DTO | war + adjacent garrison cases | PASS |

## D-217 · 拨付新鲜度

| 规范项 | 生产文件 | 验证 | 状态 |
|---|---|---|---|
| 建设只认精确 T−1 | `engine/construction.py` | `[None, stale, same, future]` 全零 + T−1 正例 | PASS |
| 科研只认精确 T−1 且不扣金 | `engine/civ_court_hooks.py` | 同矩阵 + 国库不变 | PASS |
| 探针按双时间线写下一回合拨付 | `scripts/civ_probe.py`、`scripts/civ_b5_probe.py` | 50 回合两探针 | PASS |

## D-218 · 修正夹取审计

| 规范项 | 生产文件 | 验证 | 状态 |
|---|---|---|---|
| 完整 SHA-256、规范 scope、有序来源、去重 | `domain/modifiers.py` | 值、ID、scope、source、dedupe | PASS |
| 八个消费点全部走 world wrapper | `domain/civ.py`、`engine/{construction,population,trade,mobilization,hexwar,civ_court_hooks}.py` | AST/发行门禁无 direct `resolve()` | PASS |
| 只留当前回合，无任意丢事件 cap | `domain/modifiers.py`、`domain/world.py` | next-turn clear、快照 round-trip | PASS |
| God 看全部；国家看 WORLD 与本国域 | `api/_projections.py` | God/self/other visibility | PASS |
| 兼容模式为空，不进大臣提示词 | API/agents seam | compatible + source absence | PASS |

## D-219 · 结构化承诺

| 规范项 | 生产文件 | 验证 | 状态 |
|---|---|---|---|
| 仅规范化 `terms.promise`，不做文本推断 | `domain/relations_ledger.py` | invalid/unknown/free-text cases | PASS |
| ACCEPT 转换开一条确定账并发事件 | `engine/diplomacy.py` | acceptance-only、one per recipient、replay | PASS |
| canonical JSON 写 note，summary 仅展示 | `domain/relations_ledger.py` | 精确 note | PASS |
| AFTERMATH 先机械履约再结算 | `engine/civ_court_hooks.py` | before due / fulfilled / overdue | PASS |
| 守诺一 GRATITUDE；违约反向 GRUDGE + 一次 T+1 稳定债 | ledger/deferred-effect engine | one-time outcomes | PASS |

## 全仓附加审计

- 顶层重复函数/类 AST 扫描：0；`memo_validator.py` 重复定义已删除并有回归。
- 生产代码无内置 `hash()` 结算；D-218/D-219 身份均为 SHA-256。
- D-218 七个文件覆盖八个实际消费点，无直接 `resolve()` 绕行。
- 计分层不导入朝愿判定策略；API/前端只呈现，不重算规则。
- `.git`、`__pycache__`、`.pyc`、临时依赖、测试缓存和构建目录在打包前清除。

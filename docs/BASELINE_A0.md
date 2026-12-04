# BASELINE_A0

> A0（`fix-deferred-domestic-effects`）专用测试基线。本文件只记录 A0 导致的基线变动（决断 D-121）。

## 1. 基线数字

| 阶段 | 运行器 | 结果 |
|---|---|---|
| A0 前（`WarAgent_v2_Step11_closeout` 原包） | `python3 backend/tools/run_tests.py` | `pass=877 fail=0 skip=3` |
| **A0 后（`BASELINE_A0`）** | `python3 backend/tools/run_tests.py` | **`pass=887 fail=0 skip=3`** |

两次运行均在同一沙箱、同一解释器（Python 3.13）下完成，前后对比只差 A0 的代码变更。
3 条 skip 仍为缺 `fastapi` / `hypothesis` 的环境性模块，与 Step 11 口径一致，不计入本次差距。

> 口径（D-121）：此后文档里的「877 全绿」一律读作「`BASELINE_A0` 全绿、`fail = 0`」。
> 新增断言**不得把 877 或 887 写死**。

## 2. 增量构成：+10，全部为新增用例

`backend/tests/test_deferred_domestic_effects.py`（新建，10 条）：

| 用例 | 盯的 DoD 项 |
|---|---|
| `test_due_effect_deducts_stability_and_manpower` | 到期欠账扣 `stability_cost` 与 `shortfall_manpower` |
| `test_payout_emits_structured_upkeep_event` | 发结构化事件；UPKEEP / DOMESTIC / `seq_start` 生效；可见性仅本国 |
| `test_container_cleared_and_no_repeat_deduction_at_t_plus_2` | **DoD 主线**：T 不动 → T+1 掉 0.02 且容器清空 → T+2 不重复扣 |
| `test_effect_for_later_turn_is_left_in_container` | 未到期欠账不动 |
| `test_empty_container_is_noop` | 默认状态空转（旧路径零影响） |
| `test_unknown_reason_code_is_paid_through_the_same_path` | `BROKEN_PROMISE` 走同一路径，不被分支吞掉（D-120） |
| `test_multiple_effects_same_turn_all_paid_and_ordered` | 同回合多笔欠账全付 + 字典序确定性 |
| `test_stability_and_manpower_never_go_negative` | 饱和：`Unit` 夹 [0,1]，人力不为负 |
| `test_effect_for_unknown_country_is_dequeued_without_event` | 无主欠账出队不卡死（D-120） |
| `test_replay_is_deterministic` | 跳回合重放逐字节一致 |

## 3. 受影响的旧用例清单：空

**旧 877 条零回归，无一条需要改写或重拍基线。**逐文件对比两份运行日志，`fail` 列全为 0，文件集合差异仅新增
`test_deferred_domestic_effects.py` 一项。

原因：

1. 默认世界与所有现有夹具的 `world.deferred_domestic_effects` 为空，兑现点直接返回 `(world, [])`，
   不改世界、不占 `sequence`，因此字节级回归比对不变。
2. `phase_results["UPKEEP"]` 的增量项在容器为空时恒为 0，`test_turn_orchestrator.py` 的 `> 0` 断言不变。
3. 新增的生产端接线（D-118）只在阳奉阴违真的命中时往容器里排账；现有用例断言的是
   `ExecutionContext.deferred_domestic_effects`（`test_effective_command_integration.py:67`、
   `test_insubordination.py:321`）与旧快照回填（`test_court_migration.py:401`），与世界容器的新接线无冲突。

因此 A0 实际并未触发施工文档预警的「字节级回归破坑」，但基线仍按要求单独重拍并命名。

## 4. 复现方式

```bash
cd backend
python3 tools/run_tests.py                          # 全量，期望 TOTAL pass=887 fail=0 skip=3
python3 tools/run_tests.py deferred_domestic_effects # 只跑 A0 验收，期望 pass=10 fail=0
```

注：本沙箱无网络且未安装 `pytest` / `fastapi` / `sqlalchemy`，所有数字均由仓库自带的
`backend/tools/run_tests.py`（配 `tools/stub/pytest.py`）产出，与 Step 11 记账口径相同。

## 5. 关联决断

D-117 兑现点位置与双路径 · D-118 补齐生产端接线 · D-119 `seq_start` 与阶段计数 ·
D-120 `reason_code` 一视同仁 · D-121 本基线命名。

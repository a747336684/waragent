# BASELINE_B0

> **历史基线说明：** 下列 6000 与 4788/6000 是 D-210…D-219 当场测量记录，保留用于比较；当前 D-230 君主硬预算为 10000，正文仍与本基线一致。见 `NUMERIC_STRESS_RUNTIME_FULL_PROMPT_10000_20260827.md`。

> Commit B0 `court-civ-view-scaffold` 当场实测的五席提示词体量基线。
> 这份数不是从任何文档里抄的，也不得被“估”——它只能被**重测**。

## 为何要有这个文件

B1–B4 都要往提示词里加段：内政奏报 10 行 → 13 行（B1）、时代与技术（B2）、
国策与史册（B3）、邦交账（B4）。`prompt_builder.TOTAL_BUDGET` 是 **6000** token，
超了直接抛 `PromptBudgetExceeded`。不先把“现在已经占了多少”量出来，后面四个 commit
就是在黑暗里往一个不知道边界在哪里的盂子里倒水。

## 测量条件

| 项 | 值 |
| --- | --- |
| 情境 | `scenarios/default_world.yaml`（8 国） |
| 国家 | `sorted(world.countries)[0]` = `asteria` |
| 回合 | `turn = 1` |
| 奏报 | 四臣**均奉满字段奏报**（最坏情形，非空奏报） |
| 额度 | `advisory_limits()`，`LimitSource.MEMO` |
| 夹具 | `backend/tests/_court_baseline_fixture.py` |

## 重测手段（官方、唯一）

```
cd backend && PYTHONPATH=. python3 tools/smoke_seat_prompt.py
```

该工具与 `tests/test_seat_prompt_baseline.py` **共用同一份夹具**（自行决断 D-155），
因此不会出现“工具说 4900、测试说基线 4788，两边都没错”这种无法复现的局面。

## 五席体量

| 席位 | chars | tokens | 备注 |
| --- | --- | --- | --- |
| `WAR_MINISTER` | 4603 | 2359 | |
| `FINANCE_MINISTER` | 3924 | 2144 | 最宽裕 |
| `FOREIGN_MINISTER` | 4855 | 2496 | **四臣中最紧** |
| `INTERIOR_MINISTER` | 4365 | 2404 | B1 要往这里加 3 行 |
| `MONARCH` | 8626 | 4788 | `trimmed_sections == []` |
| — `COURT_MEMOS_BLOCK` | 1192 | 874 | 君主段中浮动最大者 |
| — `MONARCH`（无奏报） | 6683 | 3570 | 奏报的真实重量 ≈ 1218 |

**文明层余量：`6000 - 4788 = 1212` token**。门槛 `MIN_CIV_HEADROOM_TOKENS = 400`（D-154）。

## 君主分段体量

| 段 | tokens | `SECTION_BUDGETS` |
| --- | --- | --- |
| `ROLE` | 1363 | 2200 |
| `OUTPUT_PROTOCOL` | 1050 | 1500 |
| `COURT_MEMOS` | 874 | 2200（`COURT_MEMOS_BUDGET`） |
| `LEGAL_ACTIONS` | 613 | 1500 |
| `WAR_SITUATION` | 308 | 2000 |
| `CURRENT_DASHBOARD` | 302 | 850 |
| `ACTIVE_RELATIONS` | 122 | 400 |
| `TAIL_REMINDER` | 112 | 120 |
| `ACTIVE_COMMITMENTS` | 17 | 250 |
| `CHANGES_SINCE_LAST_TURN` | 17 | 700 |
| `MEMORY` | 10 | 500 |

`TAIL_REMINDER` 已占 112/120——这一段几乎没有余地，往尾部提醒里再加字会直接顶破。

## 修改本基线的合法程序

1. 跑上面的 smoke 工具拿到新数；
2. 同时更新 `tests/test_seat_prompt_baseline.py` 的 `BASELINE_*` 与本文件；
3. 往 `docs/BALANCE_LEDGER.md` 补一行说明**为何变**。

光改数字不写缘由，等于把护欄拆了。断言带 ±5% 宽容（D-152）：对情境数据微调免疫，
对新增整段（百 token 量级）敏感。而“不得裁剪”与“总量不超”两条是**硬墙，不带宽容**。

## 一个观察（不作断言）

`scenarios/default_world.yaml` 的 `call_budget.input_tokens_by_seat` 对四臣与君主均记 **1200**，
而实测四臣就在 2144–2496、君主 4788。实现上没有任何代码拿这个字段做硬限制，
它看上去是**成本估算位**而不是预算上限。本文件只记录这个不一致，不在测试里断言它；
真正的预算墙是 `TOTAL_BUDGET` 与 `SECTION_BUDGETS`。`default_world.yaml` 在 B 的禁改清单上，
若该字段应当改成真实值，需由 A 侧处理。

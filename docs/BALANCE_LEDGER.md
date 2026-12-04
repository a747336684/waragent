# BALANCE_LEDGER

> 第二步共享的**平衡数值台账**。任何写进代码的魔术数字（预算、门槛、宽容带、锚点）
> 都在此登账，并写清它为何是这个值。
>
> 规则：
> - **只累加，不重写**；每方只往自己的段落追加（A 侧与 B 侧分开）。
> - 一个数值只能有**一个真源**：代码里的常量是真源，本文件记录它的住址与缘由，
>   不得把数字在此拄一遂去当另一份权威。
> - 测出来的数（如提示词体量）必须附**重测手段**，否则下一任无法验证。

---

## B 侧

### Commit B0 · `court-civ-view-scaffold`

| 项 | 值 | 住址（真源） | 缘由 |
| --- | --- | --- | --- |
| `MIN_CIV_HEADROOM_TOKENS` | `400` | `backend/tests/test_seat_prompt_baseline.py` | 自行决断 D-154。当场实测余量 1212 token，B1–B4 本就要吃掉其中一部分（计划内）；门槛取 400 而不是 1212，是为了在“还剩一段的余地”时就停下来走超预算救济顺序，而不是等 `PromptBudgetExceeded` 在跑局中炸开 |
| `BASELINE_TOLERANCE` | `0.05`（±5%） | `backend/tests/test_seat_prompt_baseline.py` | 自行决断 D-152。提示词内容依赖 `scenarios/default_world.yaml`，而那个文件在 B 的禁改清单上、却在 A 的改动路径上（A2 还要补 `cell_state` 种子）。逐字相等会让 A 改个国名就把 B 弄红；而真要拦的“加了一整段”是百 token 量级，早超 5% |
| 五席提示词体量基线 | 见 `docs/BASELINE_B0.md` | `backend/tests/test_seat_prompt_baseline.py` 的 `BASELINE_CHARS` / `BASELINE_TOKENS` | 实测值，非抖数。重测：`cd backend && PYTHONPATH=. python3 tools/smoke_seat_prompt.py`（与测试共用 `tests/_court_baseline_fixture.py`，D-155） |
| 外务为四臣中最紧席 | 2496 tokens | 同上 | 契约写的是“外务最紧”。这个次序本身就是断言（`test_foreign_is_still_the_tightest_minister_seat`），一旦变了，B1–B4 的预算目标就盯错人了 |
| `TAIL_REMINDER` 剩余 | 112 / 120 | `agents/prompt_builder.py`（A 侧常量） | 观察：这一段几乎没有余地。B1–B4 向尾部提醒里加字会直接顶破单段预算，新内容应优先进 `OUTPUT_PROTOCOL`（1050/1500）或 `ROLE`（1363/2200） |

#### 未登账的数字（有意为之）

`call_budget.input_tokens_by_seat = 1200`（`scenarios/default_world.yaml`）与实测严重不符
（四臣 2144–2496、君主 4788）。实现上无任何代码拿它做硬限制，它是**成本估算位**。
不在测试里断言它；真正的预算墙是 `TOTAL_BUDGET`（6000）与 `SECTION_BUDGETS`。
该情境文件在 B 的禁改清单上，若要校正需 A 侧动手。

---

## A 侧

（A 侧自行追加。A1 的平衡数值仍为 `~`，待 A6 统一标定；
`test_classical_clamp_bounds_are_still_unset_until_a6` 将在 A6 按计划变红。）

## B 侧 · B1（机制 11 内政文明层）

提示词体量实测（`tools/smoke_seat_prompt.py` 与 `/data/b1_smoke_civ.py`，默认情境 `scenarios/default_world.yaml`，`classical` 规则包，21 格国土）：

| 项 | 兼容局（`ruleset_id` 为空） | 文明局（`classical`） | 备注 |
| --- | --- | --- | --- |
| 内政提示词 | 4365 字 / 2404 token | 5415 字 / 2933 token | 文明层净增 ~529 token |
| 君主提示词 | 8626 字 / 4788 token | 8626 字 / 4788 token | 逐字节未变（内政三行按内容而非开关触发） |
| `COURT_MEMOS` 段 | 1192 字 / 874 token | 同左 + 286 token（单份内政奏报，3 项营造） | 预算 2200 |
| `CIV_HEADROOM` | 1212 token（门槛 400） | 1212 token | 未动 |

待调数值（均无史实依据，等长局数据）：

| 键 | 现值 | 出处 | 何时回看 |
| --- | --- | --- | --- |
| `max_proposed_works_per_turn` | 3（默认，manifest 为 `~`） | D-163 | 长局（50 回合）跑通后，看内政是否长期顶格 |
| `max_blockade_targets_listed` | 3（默认，manifest 为 `~`） | D-164 | 机制 14 封锁上线（X-A-4）后 |
| `INTERIOR_BUILDABLE_CELLS_LISTED_MAX` | 12 | D-167 | 国土规模显著变化时 |

**需要留意的一条**：`court_decision_service.py` 里的 `ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL = 3000` 是成本估算基数。内政文明局实测 2933 token，已贴到这个基数上（余量 67）。它不是硬墙（硬墙是 `TOTAL_BUDGET = 6000`），但下一次给内政加段落之前应先把这个基数重估，否则成本预估会系统性偏低。

## B 侧 · B2（机制 11 科技与时代）

提示词体量实测（`tools/smoke_seat_prompt.py`，默认情境 + `classical`）：**与 BASELINE_B0 逐字节相同**。

| 项 | B0 基线 | B2 实测 | 备注 |
| --- | --- | --- | --- |
| 军务 / 财政 / 外交 / 内政 | 2359 / 2144 / 2496 / 2404 token | 同左 | 时代与学政块按**内容**触发，无事实则不出行 |
| 君主 | 4788 token | 4788 token | 未被裁剪 |
| `COURT_MEMOS` 段 | 874 token | 874 token | 预算 2200 |
| `CIV_HEADROOM` | 1212 token | 1212 token | 门槛 400（D-154） |

原因：`classical/tech.yaml` 的价钱全为 `~`，可研清单为空，所以三个新块全部返空列表。
**这也意味着真正的体量增长要到 B5 填数时才会出现**，到时必须重测：估算内政段净增
约 60–90 token（时代行 1 行 + 学政块 ≤ 5 行），君主段净增约 25–40 token（1 行）。
内政文明局已实测 2933 token，贴近 `ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL = 3000`（余量 67），
加上上述净增将**超过**这个估算基数——B5 填数时先重估它，否则成本预估会系统性偏低。

待调数值（均无史实依据，等长局数据）：

| 键 | 现值 | 出处 | 何时回看 |
| --- | --- | --- | --- |
| `CIV_TECH_ENTRIES_LISTED_MAX` | 3 | D-167 同口径 | 科技树宽度超过 12 门时 |
| `classical/tech.yaml` 全部数值 | `~` | D-170 | **B5**（时代名与价钱一起填） |
| `research_catchup.*` 三旋钮 | `~`（产品包） | 本步 | B5；口径已定为线性 |
| 时代 `min_years` | `~` | 本步 | B5；校准锚点要求一局至多跃一级且落在中后期 |

追赶口径（D-171 附带确定，填数时征用这个形式）：
`add = add_per_era_behind × behind`，`mul = 1 + mul_per_era_behind × behind`，`behind` 先经 `max_eras_behind` 夹住。
选线性而不选指数，是因为指数追赶在落后 3 级以上时会转成“落后反而更强”，而线性只缩差距。

夹具规则包 `backend/tests/fixtures/rulesets/b2_tech_fixture/`（**数值已填，不参与对局**）：
它的数字不是平衡建议，而是为摧具体行为而选——`turn_span_years: 2.0` 配 `min_years: 5`
验的是 `turns_for()` 换算（= 3 回合，不是 5）；`t_b1(4)` 与 `t_a1(10)` 配 30 点验的是
一回合只成一门 + 溢出留池。`test_classical_pack_stays_unpriced_until_tuning` 盯住产品包仍为 `~`，
防的就是「为了让测试跑绿而提前往 classical 里填数」这类改法。

---

## Commit B3 · 遗产与国策（机制 14）

产品规则包 `scenarios/rulesets/classical/policy.yaml` 的**每一个数值仍为 `~`**（四轴八选项的修正项、四条 `cooldown_years`、三条遗产的条件与修正项）。本步只接线不定价。

### 冷却与改弦频率

校准锚点：**国策冷却 8–12 年，一局（50 回合 × 1 年）改 2–4 次**。

未定价时的行为是**永不改弦**：`cooldown_elapsed()` 读不到门槛时返回 `False`，而不是 `True`。这是故意选的下限保护（§7.6「下限同样重要」）：若把「未填价」当成「冷却为零」，未调参的规则包会退化成每回合都能改弦，恰好是要防的那种微操。

冷却换算走 `turns_for(years, world)` = `ceil(years / turn_span_years)`，**不是** `per_turn()`。classical 一回合一年，10 年 = 10 回合；夹具包一回合两年，10 年 = 5 回合。`per_turn()` 会把十年冷却算成十分之一回合，等于没有冷却——`test_cooldown_uses_turns_for_not_per_turn` 盯住这一点。

### 改弦调用的成本

| 键 | 现值 | 出处 | 备注 |
| --- | --- | --- | --- |
| `POLICY_SHIFT_TEMPERATURE` | 0.3 | 本步 | 输出只有一行，不需创造性 |
| `POLICY_SHIFT_MAX_TOKENS` | 160 | 本步 | 一行 `<POLICY_SHIFT>` + 60 字理由绑绑有余 |
| `SHIFT_REASON_MAX_CHARS` | 60 | A1 已定 | 过长是**剪短**，不是作废 |

提示词体量：【当前国策】四行 + 【本回合朝议提到的轴】≤ 四行 + 【今年可改的轴与可选项】≤ 四行 + 两行输出契约，量级 ~200 token。它**不计入** `ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL = 3000` 的三波预算，因为它不是席位调用；也不走 `minister_repair`（§7.4：解析不出就不改弦）。

真正控成本的不是单次体量，而是**发不发**：§7.3 的双条件（冷却已满 **且** 本回合有大臣提过这条轴）不满足时，一个字都不发。若改成「先发再丢」，按局计就是 50 回合 × N 国次调用；按锚点（一局 2–4 次）正确实现下是个位数，成本可忽略。`test_hook_makes_no_call_when_cooldown_has_not_elapsed` 与 `test_hook_makes_no_call_when_nobody_raised_the_axis` 用计数网关盯住 `calls == []`。

### 待调数值

| 键 | 现值 | 出处 | 何时回看 |
| --- | --- | --- | --- |
| `classical/policy.yaml` 四轴八选项全部修正项 | `~` | 本步 | **B5**（与术语词典一起填） |
| 四条 `cooldown_years` | `~` | 本步 | B5；锚点 8–12 年 |
| `long_peace.condition.years` | `~` | 本步 | B5；一局至多一两国拿到为宜 |
| `POLICY_SHIFT_TEMPERATURE` / `MAX_TOKENS` | 0.3 / 160 | 本步 | 实跑后若出现「回了一篇奔疏」再收紧 |

### 一得一失的配对（只定方向，不定大小）

| 轴（席位） | 选项 A 得 / 失 | 选项 B 得 / 失 |
| --- | --- | --- |
| `policy_military`（军务） | 常备兵：动员上限 / 金币 | 寓兵于农：金币 / 动员上限 |
| `policy_taxation`（财政） | 重赋：税率 / 人口增长 | 轻赋：人口增长 / 税率 |
| `policy_foreign_posture`（外交） | 通商：商路值 / 要塞 | 闭关：要塞 / 商路值 |
| `policy_interior_focus`（内政） | 土木：建造速度 / 研究速度 | 学宫：研究速度 / 建造速度 |

四对均为**同一对修正项互换方向**，不是四个独立旋钮。这样填数时只需定一对幅度，且两个选项天然对称——不会出现「一个选项全面优于另一个」。加载期强制每个选项至少一正一负（§7.5），单向受益的选项直接报错：那不是选择，是免费午餐。

本朝之志（`ReignGoal`）**不产生任何逐回合修正项**（契约 §0.4.3），因此它不在本台账里占任何数值位；它只进提示词。`test_reign_goal_produces_no_modifiers` 盯住这一条。

### 夹具规则包

`backend/tests/fixtures/rulesets/b3_policy_fixture/`（**数值已填，不参与对局**）：它的数字不是平衡建议，而是为测具体行为而选——`turn_span_years: 2.0` 配 `cooldown_years: 10.0` 验的是 `turns_for()` 换算（= 5 回合，不是 10）；每个选项一得一失（如常备兵 `MOBILIZATION_CEILING +0.10` / `GOLD_YIELD ×0.90`）验的是加载期的免费午餐拦截。`test_classical_pack_stays_unpriced_until_tuning` 盯住产品包仍为 `~`，防的就是「为了让测试跑绿而提前往 classical 里填数」这类改法。

**测试基线**：`pass=1086 fail=0 skip=3`（B2 末为 1061；本步新增 `test_civ_policy.py` 24 条 + 可见性新增 1 条）。

### 和平类遗产的年数（§7.1）

| 键 | 现值 | 出处 | 何时回看 |
| --- | --- | --- | --- |
| `long_peace.condition.years`（产品包） | `~` | 本步 | **B5** |
| `long_peace.condition.years`（夹具包） | 20.0 | 本步 | 不参与对局，只验换算 |
| 战事类 `war_won_outright` | 未接线 | 本步 | B4（AFTERMATH ②） |
| `first_to_tech` | 无法判定 | 本步 | 需先给 schema 补 `condition.tech` |

遗产与国策的下限口径是同一个：**未定价就不发生**。`condition.years` 为 `~` 时一枚不颁，不是当 0 年处理——否则未调参的产品包会在开局第一回合就把三枚遗产全白发出去，而遗产是**一次性、不可失**的，发错了收不回来。

年数换回合同样走 `turns_for()`：classical 一回合一年，20 年 = 20 回合（一局 50 回合，意味着只有全程持和才拿得到，这是想要的稀缺度）；夹具包一回合两年，20 年 = 10 回合。填产品包数值时的锚点建议：**一局至多一两国拿到 `long_peace`**，拿到三国以上说明年数太短。

和平计时重置不设宽限：只要本回合 `world.active_war_enemies()` 非空，起点就推到当年，一年的战事也算断了连续。若将来发现「嬣战也算断续」过于苛刻，要改的是开战信号的口径（例如改看交战规模），而不是把下限拿掉。

**测试基线**：`pass=1093 fail=0 skip=3`（§7.1 接线前为 1086；本步新增 7 条和平类遗产用例，`test_civ_policy.py` 共 31 条）。

---

## Commit B4 · 历史账（机制 15）

产品 `scenarios/rulesets/classical/ledger.yaml` 只落 schema，以下值全部保持 `~`，由 B5 长局标定；`backend/tests/fixtures/rulesets/b4_ledger_fixture/` 的数值只用于测试，禁止复制回产品包。

| 键 | 单位 / 含义 | 产品值 | 夹具值 | 谁读 |
| --- | --- | --- | --- | --- |
| `decay_per_year.GRUDGE` | 权重衰减率 / 年 | `~` | `0.10` | `decay_relation_ledgers()` |
| `decay_per_year.GRATITUDE` | 权重衰减率 / 年 | `~` | `0.20` | 同上 |
| `archive_threshold` | 无量纲权重；读取时现算归档 | `~` | `0.15` | `is_archived()` / 事实编译器 |
| `entry_warning_threshold` | 条目数 / 对偶账本；只告警不删除 | `~` | `4` | UPKEEP ⑥ |
| `foreign_entries_max` | 条 / 外务提示词 | `~` | `3` | 外务事实编译器 |
| `cause_weights.BETRAYAL` | 初始权重 | `~` | `0.80` | AFTERMATH ② |
| `cause_weights.RESCUE` | 初始权重 | `~` | `0.60` | AFTERMATH ② |
| `cause_weights.CONQUEST` | 初始权重 | `~` | `0.70` | AFTERMATH ② |
| `cause_weights.GIFT` | 初始权重 | `~` | `0.40` | 后续外交生产点 |
| `broken_promise.grudge_weight` | 初始权重 | `~` | `0.90` | `settle_due_promises()` |
| `broken_promise.stability_cost` | 稳定度比例 / 次 | `~` | `0.07` | 下一回合 `DeferredDomesticEffect` |
| `kept_promise.gratitude_weight` | 初始权重 | `~` | `0.50` | `settle_due_promises()` |

校准锚点：世仇约 15–30 年从“刻骨”褪到可归档；公开毁约稳定代价落在财政赤字（约 0.05）与政府危机（约 0.10）之间。产品未定价时默认提示词体量逐字未涨：军务 / 财政 / 外务 / 内政为 2359 / 2144 / 2496 / 2404 token，君主 4788，`CIV_HEADROOM=1212`。

---

## Commit B5 · civ-step2-closeout 最终定价（覆盖 B4 的 `~`）

> 本节是 B5 正式产品值，优先于上方 B4 阶段的“产品仍为 `~`”记录。B5 只调 B 侧规则数值，不改 A6 的世界层公式或 3 点 / 回合 clamp。

### 科技与时代

| 项目 | 最终值 |
| --- | --- |
| `default_focus` | `""` |
| `research_catchup.add_per_era_behind` | `1.0` |
| `research_catchup.mul_per_era_behind` | `0.15` |
| `research_catchup.max_eras_behind` | `3` |
| 时代驻留年数 | `0 / 10 / 12 / 12` |
| `era_1` 三门成本 | `8 / 9 / 7` |
| `era_2` 三门成本 | `10 / 11 / 9` |
| `era_3` 三门成本 | `13 / 14 / 11` |
| `era_4` 三门成本 | `16 / 17 / 14` |

### 国策与历史账

| 项目 | 最终值 |
| --- | --- |
| `max_proposed_works_per_turn` | `3` |
| 四轴改弦冷却 | `10.0 年` |
| `decay_per_year.GRUDGE / GRATITUDE` | `0.10 / 0.20` |
| `archive_threshold` | `0.15` |
| `entry_warning_threshold` | `4` |
| `foreign_entries_max` | `3` |
| `BETRAYAL / RESCUE / CONQUEST / GIFT` | `0.80 / 0.60 / 0.70 / 0.40` |
| 毁约怨权重 / 稳定代价 | `0.90 / 0.07` |
| 守约恩权重 | `0.50` |

### 长局锚点

`50 turns / seed 20250206 / research_share 0.55`：八国各完成 12 门科技；时代于 `T1/T11/T23/T35` 进入；各国 3 次改弦；`asteria` 得 `first_to_tech + long_peace`，其余七国得 `long_peace`；历史账样本 `4 total / 1 active / 3 archived`；快照 `176463 → 184814`，增长比 `1.047324`。

### 提示词与回归

兼容局四臣 `2359 / 2198 / 2496 / 2403`，君主 `4788`，余量 `1212`；B5 文明局四臣 `2482 / 2369 / 2583 / 3095`，君主完整实渲染 `4987`，余量 `1013`。最终后端全量 `1176 pass / 0 fail / 3 skip`，B5 目标契约 `132 / 0 / 0`。

## B5 合流最终拨付与科研价格（D-212 / D-214）

| 槽位 | 最终值 | 口径 |
| --- | ---: | --- |
| `works_grant_factor_adopted` | `1.0` | 全额工程拨付 |
| `works_grant_factor_partial` | `0.5` | PARTIAL / UNSTATED 半额 |
| `research_gold_per_point` | `10.0` | 新增并实际投入的每研究点金币成本 |

最终 50 回合探针：`research_share=0.55`、每国每回合科研申请 `100` 金；八国各完成 `[11]` 门，最终均到 `era_4`，时代节奏 `era_1@T1 / era_2@T11 / era_3@T23 / era_4@T35`；快照增长 `1.050804×`。相比旧的免费科研探针，完成数由 12 调整为 11，这是 D-214 资源约束生效后的正式锚点。

## D-230 完整提示一万预算增补（2026-08-27）

本轮不改战斗、经济或文明平衡常数；只改变君主提示接纳阈值，正文恢复 D-225 原样。

| 项目 | D-225 / 首次复验 | D-230 冻结口径 |
|---|---|---|
| 君主总预算 | 6000 | 10000；按实际组装单消息核算 |
| 常规 T1 smoke | 4788/6000，余量 1212 | 4791/10000，余量 5209 |
| `COURT_MEMOS` 分段墙 | 2200 | 10000；合法全文实测 2267–2413，不缩写 |
| `LEGAL_ACTIONS` 分段墙 | 1500；真实日志峰值 1326 | 10000；保留每个动作各自完整目标表 |
| 新增压缩路径 | 中间修复曾存在 | 全部删除；提示字符串与 D-225 AST 常量一致 |
| 30 回合长字段最大实际君主提示 | 旧局峰值 6760/6000 | 6640/10000，问题调用 0 |
| `FORTIFY` | 不看国库也宣告 | 成本 `base × (level+1)` 可负担才宣告 |

只提高总预算而不调整动态分段墙的第一次复验产生 120/120 君主降级，原因全部是 `COURT_MEMOS=2267–2413 > 2200`，总提示仅约 6230–6628/10000。这是本轮再次检查实际发现并修复的新增问题。

## D-218 当前回合审计载荷

D-218 开启后，每次实际夹取都必须落结构化事件；有界方式是跨回合清理而不是按条数截断。50 回合 Court 探针快照改为 `176514 → 208764`（`1.182705×`），World 探针为 `176504 → 192727`（`1.091913×`）。`civ_b5_probe.py` 的历史累积护栏据此由 `<1.10` 调整为 `<1.25`；该值只防历史事件泄漏，不是生产事件条数上限。

---

## 2026-08-28 · 真实运行后的最小数值调优

**变更**：`scenarios/rulesets/classical/policy.yaml` 将 `max_proposed_works_per_turn` 从 `3` 调为 `1`。这只收紧每回合内政可提交的营造槽位，不改变设施价格、建设速度、科研价格、贸易、战斗、计分或任何机制契约。

**触发证据**：D-230 的真实回复样本含 4 国 × 9 回合 = 36 份内政奏报；共提交 104 项营造（`GRANARY 37`、`MARKET 31`、`ROAD 36`），几乎每回合顶满 3 项。营造加科研的请求均值为 `497.50` 金、中位数 `540` 金；财政席上限均值仅 `146.64` 金、中位数 `180` 金，35/36 个国家—回合超出上限，君主对内政作出 `PARTIAL` 的比例也为 35/36。

**反事实口径**：保留这 36 份奏报的既有排序，仅按槽位数截取，并以当前规则包的设施价格重算请求。3 槽时只有 1/36（2.8%）请求不超过财政上限；1 槽时均值降至 `211.39` 金、中位数 `220` 金，14/36（38.9%）不超过上限。此计算不把财政建议误当成引擎硬上限，也不宣称能预测下一次 LLM 选择；它只证明 3 槽是本次持续失配的主量级来源，1 槽是唯一显著缩小差距的最小规则包改动。

**明确未改**：
- 未提高 `food_per_pop` 或 `food_per_capita_per_year`。真实样本虽出现 8 个结算间隔内存粮增加 `+7002` 到 `+13314` 的强信号，但默认世界的独立 50 回合敏感性实验中，仅将人均口粮由 `0.0100` 提至 `0.0125` 就产生 32 次饥荒事件；缺少该实跑地图与事件快照，不能用全局消费率修复局部富粮。
- 未动科技价格：33/36 次选择 `era_1_tech_a` 可能来自价值、前置关系或提示顺序，当前样本不足以区分。
- 未动贸易、军事成本、计分：贸易/封锁、财政下滑和战果缺少完整事件流；当前全 HOLD 计分诊断也未支持“经济分数压制”的判断。

**复验门槛**：保持既有 `civ_probe`、`civ_b5_probe`、静态/运行时 numeric-stress、Court release gate、后端及前端全量回归全部通过；下一次真实模型局须记录逐回合工程请求、君主裁断、实际拨付、工程状态及粮食流，验证内政 `PARTIAL` 率是否下降且工程完成量不退化。

## 2026-08-28 · 第一波并行预算语义修复

| 项 | 更新后 | 住址（真源） | 缘由与重测 |
| --- | --- | --- | --- |
| 财政提示词基线 | `4247` 字 / `2405` token | `backend/tests/test_seat_prompt_baseline.py` | 补明财政与内政同属第一波并行：财政上限是供军务、外务与君主参考的风险控制建议，不是已经拨给内政的预算；削减建议是预先优先级。重测：`PYTHONPATH="$PWD:$PWD/backend" python3 backend/tools/smoke_seat_prompt.py` |

本次未改变三波调度、预算数值、校验器或拨款结算；只消除两席将「申请」误解为「已获拨款」的提示词歧义。

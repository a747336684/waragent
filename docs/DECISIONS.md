# DECISIONS

> 本文件记录**施工文档未定义、由实现方自行决断**的条目。
> 授权来源：2026-08-06 「未定义的东西自行决断，目标是游戏质量最大化。自己加的东西要写入文档」。
>
> 规则：
> - 只累加，不重写；编号一经分配永不回收。
> - 源码里用 `[自行决断 D-xx]` 就地标注，并回指本文件。
> - **契约本身（字段名、状态名、函数名、模块边界）仍不得擅改**；
>   下列决断只填空，不推翻施工文档已明确的条款。唯一例外是 D-01 与 D-06，
>   两者都是把实现**向施工文档对齐**，而不是偏离它。

适用项目：waragent v2.0（五席朝廷）
最后更新：2026-08-06（Commit 2）

---

## 编号约定

| 前缀 | 含义 |
|---|---|
| `C-xx` | Commit 1 时已做出、当时以「待确认问题」形式记录的决断，本次补登入册 |
| `D-xx` | 新授权下作出的决断（Commit 2 起） |

---

# Commit 1 追认的决断（C-01 … C-06）

## C-01 「契约缺口」模型的字段集取最小必要项

**缺失点**：施工文档 §4 引用了 11 个模型，但没逐条给出字段清单。

**决断**：字段集取「正文散文描述的最小必要项」，并在源码内用 `[契约缺口]` 就地标注依据章节。
宁可少字段也不多发明字段：后续 Commit 发现不够时补一个，代价远小于先铺一堆没人写的字段。

**游戏质量理由**：多余字段会被后续提示词当真，倒逼 AI 填无意义的内容，直接污染朝议质量。

## C-02 `CourtConstants` 全字段无默认值

**缺失点**：§16 只给了常量语义，没给数值。

**决断**：全部设为**必填无默认**，缺值即报错；而不是随手填一组「看起来合理」的数。
首版基线值推到 Commit 7（信任与人事），写入 `default_world.yaml` 推到 Commit 10。

**游戏质量理由**：数值是玩法本身。在没有任何实战回合可观察时拍数，等于把平衡锁死在盲猜上；
而“缺值报错”能保证默认世界必须保持 `court_enabled: false`，不会半成品上桌。

## C-03 君主人格镜像校验

**缺失点**：§4.3 只说「与在任君主的 `monarch_persona` 校验」，未明写双向规则。

**决断**：`MONARCH ⇒ 必须有 monarch_persona`；`非君主 ⇒ 必须为 None`。双向强制。

## C-04 六个辅助枚举不入 §4.1 契约表

`DeficitVerdict` / `FactionAttitude` / `LimitSource` / `DeliveryTone` / `LineStatus` / `AdvisoryLine`
取自提示词文档附录 A–D 的机器字段取值域，定义为**实现级枚举**，不冒充 §4.1 契约枚举。

## C-05 备忘录字符上限只导出不强制

`STANCE_MAX_CHARS` 等 8 个常量已按提示词文档定义，但**不**在 DTO 上截断。
截断属 Commit 3 `memo_validator` 职责，且截断必须留痕（§2.6），在 DTO 层静默截断会把痕迹吃掉。

## C-06 backend 场景副本保留

只改**读取方**（测试 fixture 改指根目录唯一真源），不删 `backend/app/scenarios/default_world.yaml`，
因为 `test_hex_upgrade.py` 正是用来断言两份副本同步的。删除属于独立清理任务。

---

# Commit 2：`court-schema-and-repositories`（D-01 … D-16）

## D-01 `CourtMinute.advisory_limits` → `advisory_lines`

**冲突点**：§12.1 推荐 DTO 逐字写的是 `advisory_lines`，Commit 1 实现成了 `advisory_limits`。

**决断**：改回 `advisory_lines`，类型仍为 `AdvisoryLimits`。
这是**修正实现偏离**，不是修改契约：施工文档才是真源。

**位置**：`app/domain/court_minutes.py`

## D-02 迁移代码住在 `database.py`，不新开模块

**缺失点**：§13.1 说「启动时就地迁移」，未说代码放哪。

**决断**：放 `persistence/database.py`。依据是 §15 Commit 2 的文件清单只列了
`database.py` / `repositories.py` / `snapshots.py` 三个改动点，没有新模块。
**不得引入施工文档未要求的抽象层**（不引 alembic）。

## D-03 版本号与基线追记

**决断**：`schema_migrations(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)`；
版本字符串 `0001_baseline` / `0002_court_step1`。

对一份已有 v1.46 库：**不**探测业务表是否存在，而是以「`schema_migrations` 里没有
`0001_baseline` 行」作为追记触发条件，追记后再跑后续迁移。

**理由**：探测业务表会把「空库」与「旧库」混淆；版本表自身的缺席是唯一无歧义的信号。

## D-04 `executed_commands.payload_json` 存完整 `ExecutionContext`

**缺失点**：§13.2 只说要有 `executed_commands` 表，未说 payload 存什么粒度。

**决断**：存**完整的 `ExecutionContext` JSON**（内含 `effective_command`、`resource_envelope`、
`diplomatic_delivery`、`deferred_domestic_effects`、`deviations`）。

**理由**：§13.2 明说 `court_minutes` 只是**审计投影**、不得驱动结算，那么「偏离后真正被执行的
那份命令」就必须有一个权威存放地，否则 §2.2（官方/实际分离）无处落实。
§16.2-6（官方 payload 哈希不变）仍然成立：`commands` 表一字未动，已由
`test_official_and_executed_commands_live_in_separate_tables` 锁住。

**游戏质量理由**：玩家要看的正是「朗说的」与「实做的」之差。两份都存全，才能做出对照展示。

## D-05 `list_by_turn` 的确定性排序

**缺失点**：§13.3 未规定排序。

**决断**：`country_id ASC` → 席位序（SQL `CASE`，由 `COURT_SEAT_ORDER` 生成）→
`created_at ASC` → `id ASC`。`ELSE -1` 使 `seat IS NULL` 的旧行排在五席之前。

**理由**：字母序会把「户部」排到「兵部」前面，与朝议呈现顺序不符。四级排序保证同一快照
任何时候读都是同一顺序（对应 §2.8 确定性）。

**位置**：`repositories.py::_seat_rank_sql`

## D-06 新增 `PredictionStatus.VOIDED`

**冲突点**：§11.2 要求换人后「未决预测改为失效状态并保留来源」，但 §4.1 的四态枚举没有对应成员。
（Commit 1 把它列为待确认问题 #3，未动。）

**决断**：在四态之后追加 `VOIDED`。不复用 `INDETERMINATE`。

**理由**：`INDETERMINATE` 的语义是「无法机械判定」，`VOIDED` 是「人都不在了所以不算」。
混淆两者会让 §16.1 的预测审计不可分辨，也会让信任曲线的可解释性变差。

**游戏质量理由**：玩家看到「前任兵部尚书的 3 条预言因换人作废」与「3 条无法判定」是两种完全不同的叙事。

**连带修改**：`tests/test_court_models.py::test_court_enums_match_contract` 的枚举断言同步加一项。
该用例是契约看守，必须与契约同步，否则就是锁住一个已知错误。

**位置**：`app/domain/court.py`

## D-07 索引命名与数量

§13.2 明确要求两个：
- `ix_agent_calls_sim_turn_country_seat`
- `ix_agent_calls_sim_turn_session`

**自行追加两个**（服务于新 Repo 的 `list_by_turn`，否则每次都是全表扫描）：
- `ix_executed_commands_sim_turn`
- `ix_court_minutes_sim_turn`

命名一律 `ix_<table>_<cols>`，与 v1.46 已有索引（`ix_events_sim_turn` 等）同风格。

## D-08 `court_minutes.payload_json` 存完整 `CourtMinute`

列（`simulation_id` / `turn` / `country_id` / `session_id`）**只作查询键**，不作真源；
真源是 `payload_json`。避免列与 JSON 两处变更导致不一致（对应「状态变更集中」硬性要求）。

## D-09 基线 DDL 冻结在 v1.46 形状

**决断**：`_DDL_STATEMENTS` 不得包含任何朝廷表/列/索引。朝廷 schema **只**由
`0002_court_step1` 引入。

**理由**：这样「全新建库」与「旧库升级」走的是**同一段代码**，两条路径必然收敛到同一份 schema。
否则会出现经典的「开发机新建库正常、玩家旧存档升级后缺列」。

**看守用例**：`test_baseline_ddl_contains_no_court_artifacts`、
`test_upgraded_schema_matches_a_freshly_created_database`。

## D-10 `ExecutedCommandRepo` 的行 ID 确定性

**决断**：主键为 `f"{sim_id}:{turn}:{country_id}"`，**绝不用随机 UUID**。

**理猁**：§16.3 要求同一输入可重放。随机主键会让幂等重试变成插入第二行，直接破坏 §16.2-7。

## D-11 schema 相等断言比对列集合，不比对 DDL 原文

**决断**：比对 `{表名: sorted(列名)}` + 索引名集合，而不是 `sqlite_master.sql` 文本。

**理由**：`ALTER TABLE ADD COLUMN` 会重写 SQLite 存储的 DDL 文本，空白与子句顺序均与新建表不同。
原文比对会产生大量假失败，而 DoD 关心的是结构相等。

## D-12 两张新表均用 `INSERT OR REPLACE`

**决断**：`executed_commands` 与 `court_minutes` 的写入一律 `INSERT OR REPLACE`。
`court_minutes` 另带 `UNIQUE(simulation_id, turn, country_id)`。

**理由**：§16.2-7 要求幂等重试写回相同内容。报 `IntegrityError` 就会把一次无害重试变成回合失败。
注意这与 `idempotency_keys` 的「重插必须报错」是**故意不同**的：那里保护的是首次响应不被覆盖。

## D-13 `SnapshotFormatError` 继承 `ValueError`

**决断**：新异常 `SnapshotFormatError(ValueError)`。pydantic `ValidationError` 仍原样向上抛。

**理由**：既满足「外部输入必须校验、给可见提示」的硬性要求，又不弄红任何已有的
`pytest.raises(ValueError)` 与调用方 `except ValueError`。绝不静默 `except: pass`。

## D-14 `court_enabled` / `court_constants` 不进旧快照回填默认表

**决断**：`_LEGACY_COURT_DEFAULTS` 只含 §13.4 明列的三项：
`courts={}`、`deferred_domestic_effects=[]`、`court_schema_version=0`。

**理由**：`court_enabled` 的 Pydantic 默认已是 `False`、`court_constants` 已是 `None`，
本身就是 §17.1 的兼容模式。写进回填表只会多一个需要同步维护的真源。

**回填只在内存发生**：不回写 SQLite，历史快照 JSON 保持原样（可审计）。
默认值每次 `json.loads(json.dumps(...))` 深拷贝，避免两次加载共享同一个可变容器。

## D-15 v1.46 测试夹具由基线 DDL 派生，而非手抄副本

**决断**：`test_court_migration.py::_v146_ddl()` 取 `_DDL_STATEMENTS` 减去 `schema_migrations`。

**理由**：手抄一份 v1.46 DDL 副本会逐渐腐烂，最终变成「拿应付考试的假库验真升级」。
派生式夹具的正确性依赖 D-09，而 D-09 由同文件第一个用例直接看守。两者互锁。

## D-16 两个新 Repo 的方法集

**缺失点**：§15 只写了「Repo」两个字，未列方法。

**决断**：只开当前有调用方或 DoD 需要的最小集，不预先铺设。

| Repo | 方法 |
|---|---|
| `ExecutedCommandRepo` | `save_batch` / `list_by_turn` / `get_for_country` |
| `CourtMinuteRepo` | `save_batch` / `list_by_turn` / `list_for_country` / `get` |
| `AgentCallRepo` | 新增 `list_by_turn(..., seat=None)`（原有 `save_batch` / `count` 不变） |

`CourtMinuteRepo.list_for_country` 是为 Commit 7 的信任回读预留的唯一一个方法，
因为 §10.2 的回读必然需要跨回合查一国的历史；其余一律不预先实现。

---

## 仍然保留的「不自行决断」项

下列**不属于「未定义」**，而是施工文档已明确排期的，因此不适用自行决断授权：

| 项 | 施工文档依据 | 归属 |
|---|---|---|
| `TurnPhase.INSUBORDINATION` | §14.2 已明确排给 Commit 8 | Commit 8 |
| `CourtConstants` 首版数值 | §16 | Commit 7 |
| 数值写入 `default_world.yaml` | §17.3 门槛 | Commit 10 |
| 备忘录截断与夹回 | §5.4 / C-05 | Commit 3 |

---

## Commit 3 `minister-memo-pipeline`

本提交新增 D-17 … D-32。口径与前两步一致：`C-` 是契约缺口的补定，
`D-` 是施工文档未规定、由本层自行决断的实现选择。

### 解析与分型

**D-17 不建动作名别名表。**
`memo_parser` 只做字面归一（大小写、全角半角、连字符、全角冒号、全角竖线、
全角数字），**不**把「进攻」猜成 `ASSAULT`。理由：猜错一次就是一回合的错误
决策，而玩家看不到猜的过程。非法动作名走 `ILLEGAL_ACTION` 警告丢提议，不静默纠正。

**D-18 必填集取最小。**
`REQUIRED_MEMO_FIELDS` 只收「没有它这席就不成立」的行：军务 4 行、财政 4 行、
外务 2 行、内政 4 行。**行缺失**才判结构失败；行存在但填 `NONE` 不算。

**D-19 新建四值 `MemoIssue`，不动旧的 16 个 `ValidationCode`。**
`NO_MEMO_BLOCK / SEAT_MISMATCH / MISSING_FIELD / MALFORMED_FIELD`。旧枚举服务于
领袖链路的动作合法性，与奏报的结构合法性不是一回事（§2.2 不变式：旧 16 个不增不改）。

**D-19b 未知目标置空，不判失败。**
`TARGET_n` 填了不存在的地区：把 `target` 置 `None` + `UNKNOWN_TARGET` 警告，
奏报仍成立。理由：§2.4「大臣之言是线不是墙」——大臣说错地名是人物缺陷，
不是系统故障；君主应该看到这份残缺的奏报并自己判断。目标匹配同时接受带括号与不带括号
（提示词附录 A 第 6 条要求「连同括号一并照抄」）。

**D-20 `BUDGET_REQUEST` 部分可解析则夹 0。**
整行无法解析 → `MALFORMED_FIELD`；至少一个段可解析 → 缺的那个置 0 并发
`MISSING_SEGMENT` 警告。只写了 `gold=` 的奏报仍然是一份可用的奏报。

**D-21 外交 `content` 上限 200 字。**
提示词文档未给限制。200 字足够写完一封国书的意思，又不至于把后续提示词预算吃掉。
超长截断 + `TRUNCATED` 警告（C-05 的落地点就在 `_truncate`）。

**D-31 `STABILITY_COST_UNKNOWN_WARNING` 桥接。**
`InteriorMemo.mobilization_stability_cost` 在 DTO 上不可为空。当 `stability_cost` 段
无法解析时，奏报存 `0.0` 并发出固定警告串
`MISSING_SEGMENT:MOBILIZATION_LIMIT:stability_cost`；`build_advisory_limits` 识别这串，
把**线**上的 `stability_cost` 置 `None` / `UNKNOWN`。这样 §5.4「不伪造 0」在真正起作用的
那一层（咨询线）得到遵守，而不必改动 Commit 1 已冻结的 DTO。
同理：`BUDGET_CEILING` 缺段退化到**真实存量**而不是 0——归 0 等于饿死全国。

### 修复与降级

**D-22 `SICK` 映射为 `AgentCallStatus.DEGRADED`。**
`SeatOutcome` 有 `SICK`，`AgentCallStatus` 没有，而 §2.2 禁止改旧枚举。
因此传输层状态记 `DEGRADED`，席位级结果记 `SeatOutcome.SICK`，两层各记各的。

**D-22b 夹回警告不触发修复。**
`normalization_warnings` 是**已经处理完**的降级痕迹，不是结构性失败。
`URGENCY: 9` 夹回 5 后直接 `COMPLETED`，不烧一次 LLM 调用。

**D-23 `SeatResult` 形状锁定。**
`(seat, memo, outcome, reason, agent_call, failure_first, failure_second)`。
对齐旧链路的 `DecisionOutcome`，Commit 4 的编排器直接消费它。
`outcome=SICK` 时 `memo` 恒为 `None`（§2.5 失败不造假）。

**D-30 大臣调用的 `transport_retries=0`（历史记录，2026-08-11 已被运行策略覆盖）。**
最初 §5.3 要求大臣调用不做传输重试；当时重试次数住在 `LlmConfig` 而不是
`LlmGateway.call()` 的参数上。本步只保证**分型层**最多一次修复
（`MINISTER_REPAIR_MAX_ATTEMPTS = 1`）。当前的显式运行策略见 D-47：大臣与君主
统一继承网关的总传输重试配置。

### 按席位编译

**D-24 白名单用五个不同的类型，不用 `dict` 过滤。**
`FinanceVisibleFacts / InteriorVisibleFacts / WarVisibleFacts / ForeignVisibleFacts /
MonarchVisibleFacts` 各自是独立的冻结 dataclass。
这样「财政能不能看到战线部署」是一个**类型问题**：写错了在测试里是
`AttributeError`，而不是悄悄泄露。`test_court_state_compiler.py` 逐字锁死五个字段集。

**D-25 财政 / 内政的 `legal_actions` 为 `None`。**
它们不提军事与外交动作，给了就是邀请越权。军务只得到军事那一半，
外务只得到外交那一半（同时清空 `attack_target_owners`），君主得到全集。
删减用 `dataclasses.replace`，不就地改写原事实。

**D-26 记忆裁剪的三个上限。**
`SEAT_MEMORY_MAX_ENTRIES = 6` / `SEAT_MEMORY_MAX_CHARS = 600` /
`SEAT_MEMORY_HORIZON_TURNS = 10`。§6.1 只给了排序规则（未决预测优先、最近优先、
已过期丢弃）没给阈值。依据是 §16.2 的提示词预算：大臣提示词比领袖提示词短，
记忆段不应压过仪表盘。挂着未决预测的记忆**不受回望窗口限制**，否则一个长期
预测会在到期前被自己忘掉。字数超预算时**至少保留一条**，不返回空。

**D-27 §6.1 助手只做薄层公开包装，零行为变化。**
`state_compiler.py` 末尾新增 15 个公开函数（`relation_label`、`treaty_digest`、
`negotiation_pressure` 等），逐个转调同名私有函数。目的是让 `court_state_compiler`
不必伸手进别人的私有实现（§2.7 模块边界），同时保证五席链路与领袖链路
用的是同一套数字。**更深的抽取故意不做**（见痕迹提醒）。

**D-27b `trust_band` 的取法。**
`normalized_band(clamp(trust, 0, 1))`，与仪表盘其他模糊档同一函数。
无朝廷状态时 `trust_band` 为**空串**而不是 0.5 的档位：未知就是未知，不伪造中间值。

**D-28 外务看到的战线趋势直接由战局档映射。**
优势→推进、均势→胶着、劣势→后退。不另立公式，避免两套口径在同一回合
对同一条战线给出相反描述。外务拿到的是 `WarDigest`，里面**没有**部署数字。

**D-29 `build_advisory_limits` 住在 `memo_validator`。**
它把两份奏报合成一条咨询线，输入输出都是奏报层的东西，不需要世界状态。
放在编译器里会把世界依赖拖进一个纯函数。称病回退也在这里：财政称病→真实存量 +
`DEGRADED_STOCK`；内政称病→预备人力 + `stability_cost=None` / `UNKNOWN`。

**D-32 `memo_context_for` 用 `isinstance` 从白名单类型反推存量。**
另一条路是给 `CourtViewPackage` 加三个存量字段，但那等于给每一席都发一份国库余额，
把 D-24 刚立的类型层白名单捕一个洞。现在：财政拿到 gold/manpower/food，
内政只拿到 manpower/food，军务与外务拿到三个 0——它们本来就没有任何需要
夹回存量的字段。

### 痕迹提醒（附录有、施工文档未要求，本步不实现）

1. **民食需求量公式缺失。** 内政需要判断「粮够不够吃」，但两份文档都没给人口→口粮
   的换算。本步只暴露 `population_total` 与 `food_stock` 两个原值，不发明系数。
2. **`compile_decision_package` 内联的仪表盘未抽取。** 把它拆成纯函数会动到 609 条
   旧测试的基线，收益不抵风险。D-27 的薄层包装已足够支撑 Commit 3、4。
3. **大臣调用的 `transport_retries=0`。** 这是历史占位，已由 D-36 / D-47 覆盖。

---

## Commit 4 `three-wave-court-orchestrator` 决议（D-33 起）

**D-33 `LlmConcurrencyCoordinator` 住在 `llm_gateway.py`，由 `runtime_config` 按容量元组缓存。**
§7.2 点名要改的四个文件里，只有 `llm_gateway.py` 是「网关自己的地盘」。协调器是
网关的并发底座，不是配置项，放配置模块会让网关反向依赖配置。缓存键取
`(global_concurrency, per_country_concurrency)`：容量没变就复用同一组信号量，
否则「随机模型模式每模型新建网关」会各带一套信号量，进程级限流形同虚设。

**D-34 `court_mode` 落在 `LlmRuntimeConfig` 与 `Settings.llm_court_mode`。**
§7.2 要求「朝廷启用时 per_country_concurrency 下限为 2，配置 API 对更小值返回明确错误」。
难点是设置 API 是**全局**的，而 `court_enabled` 是**每局**世界状态里的字段，
写设置时根本看不到有哪些局在跑。因此另立一个全局 `court_mode` 开关表达
「这台机器打算跑五席」，由它去校验并发下限；`world.court_enabled` 仍然是每局的
真开关，两者互不覆盖。校验发生在**落盘之前**，配置 API 返回 422 + 原文。

**D-35 `seat` 只进日志，不进并发键。**
§7.2 末句明令「调用日志不能把 seat 塞进 country_id 伪造并发键」。实现上
`call()` 收到的 `seat` 只写进 `gateway.last_seat` 供日志与排障，
信号量一律按 `country_id` 取。否则同国四臣会各自拿到一把「国家信号量」，
每国并发下限 2 的约束会被悄悄架空。

**D-36 `transport_retries` 做成 `call()` 的按次覆盖参数。**
最初它让大臣传 0、君主沿用网关默认。2026-08-11 的运行策略改为：大臣显式传入
当前 `gateway.config.transport_retries`，故四席与君主统一使用设置页的总重试数。
`_execute` 内部仍用 `attempts_max = 1 + transport_retries`。

**D-37 三波调度器用单个共享线程池，不用嵌套并发。**
§3.3 明确禁止「每国一个外层线程、线程内再开池」。实现是把
「所有国家 × 本波席位」铺平成一维任务表，交给一个
`ThreadPoolExecutor(min(max_workers, len(tasks)))`。真正的在飞请求数由 D-33 的
协调器兜底，线程池只决定有多少任务能同时排队等名额。任务数为 1 时退化成串行循环，
省掉一次线程池创建。

**D-38 会话 ID 用 sha256，不用内置 `hash()`。**
§2.7 的确定性不变量。取材 `simulation.id | random_seed | turn | country_id |
"court-session-v1"`，截 16 位十六进制，前缀 `cs_`。内置 `hash()` 跨进程加盐，
同一局重放会得到不同 ID，纪要与回读就对不上账。

**D-39 `CourtSession` 可变，`CourtSessionResult` 冻结。**
三波之间有硬屏障，每波只写自己那几个格子，读写不会交叉，因此不需要每波
深拷贝一份不可变快照。跑完三波后 `to_result()` 一次性冻结，并在冻结时校验
「恰好五条逻辑席位记录」——凑不齐就抛，因为那是编排器自己的契约破坏，
不是席位级失败，不该被静默降级掉。

**D-40 提示词以 `SeatPromptRenderer` 协议注入，本步只提供显式 STUB。**
施工文档扉页写明「本页不抄写任何提示词正文」。因此模块里只有一个
`render_seat_prompt_stub`：函数名自报 STUB，只渲染机器字段与本席可见事实，
不含任何人格、执念、语气、训诫正文。人格文本住在《五席提示词全文》，
由后续提交的正式渲染器按席位注入。保留它是为了让三波调度能端到端跑通并被
真实网关烟测，而不是冒充完成品。已列入 `PROJECT_STATE.md` 占位清单。

**D-41 大臣采样参数取 `temperature=0.6` / `max_tokens=700`。**
两份文档都没给大臣的采样参数。奏报是**格式严格、篇幅受限**的结构化输出
（四臣字段上限合计不过数百字），温度取君主档与修复档之间，
`max_tokens` 与 `MINISTER_REPAIR_MAX_TOKENS` 对齐，避免修复轮比首轮还宽松。

**D-42 每国网络调用上限定为 10。**
§7.3 给了「最少 5、最多 10」两个数，但没说 10 是怎么摊的。本实现的摊法：
四臣各允许一次结构修复（4 + 4 = 8）+ 君主首轮与一次语义修复（2）= 10，
正好封顶。这里的「最多 10」只统计首轮与语义/结构修复；不计入运行时可配置的
传输重试。当前四席与君主均使用总传输重试配置，因此实际 HTTP 尝试数可能超过 10。

**D-43 `estimate_call_budget()` 加键不改键。**
§7.3 要求分开报告 `logical_seat_records`、`network_calls_min/max`、
`estimated_prompt_tokens`。旧的七个键
（`gateway_configured` / `country_count` / `remaining_turns` /
`min_calls_per_turn` / `max_calls_per_turn` / `min_calls_total` / `max_calls_total`）
**原样保留**，因为 `test_turn_orchestrator_decision_integration.py` 逐字断言它们，
而 §2.1 说旧接口不推倒。新增键为 `court_enabled`、`active_country_count`
与 §7.3 的三组。旧模式下新键照样有值（每国 1 条逻辑记录），不是只在朝廷模式下才出现。

**D-44 `ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL = 1200`。**
§7.3 要 `estimated_prompt_tokens`，但没给单次调用的 token 口径。取 1200 是
Commit 3 白名单视图的量级粗估（四臣只看本席字段，君主看完整仪表盘，平均后取整）。
它**只用于距算展示**，不参与任何判定、不触发任何限流，改动它不会影响行为。

**D-45 席位级异常转成 `SEAT_ORCHESTRATION_ERROR` 的称病结果。**
§7.4 要求调度器捕获席位级异常并转换为 `SeatResult`。分两层兜底：
波函数内的 runner 先捕获并产出称病结果（带原因码），调度器再兜一层只记日志——
双保险是因为一旦漏网，该席就没有 `SeatResult`，`to_result()` 会把整国拖垮。
只有世界不变量、持久化、版本冲突才允许整回合失败。

**D-46 `decide_courts_for_all_countries` 增加 `timings_out` 出参。**
§15 的 DoD 要求「带时间戳的 stub 证明同波两席重叠、第二波最早开始不早于第一波
最晚结束」。返回值形状由 §7.1 锁死为会话结果列表，不能塞时间戳；
所以用一个可选的出参列表，不传就完全不产生开销。

**D-47 出局国家不参加朝议。**
与旧 `decide_all_countries` 同口径，用 `world.is_country_active()` 判定。
预算估算里也用活跃国家数而非国家总数，否则一局打到后期，估算会持续虚高。

### 痕迹提醒（Commit 4 新增）

4. **君主提示词尚未注入四份奏报与两条咨询线。** 本步第三波复用旧的单领袖管线
   （`decision_service.decide_for_country`）产出官方命令，因此君主看到的仍是旧的
   决策包，`CourtSessionResult.ruling` 恒为 `None`。把奏报摘要与两条线喂进君主视野、
   解析 `ADOPTED_FROM` / `REJECTED` / `RULING_REASON` 并归一为 `CourtRuling`，
   是 §5.5 的内容，排在 Commit 5 `monarch-ruling-compatibility`。本步先把
   **调度与隔离**做正确，君主视图已按 §6 编译并存进 `session.views` 备用。
5. **§3.2 的 UPKEEP 顺序缺陷本步未修。** §1.1 指出「决策实际读到 UPKEEP 之前的快照」。
   彻底修它要重排 `_advance_locked` 的三段事务边界，会动到 SSE 阶段序与幂等重放，
   影响面远超本步。本步只把朝议接进现有的 Phase B 位置，顺序缺陷原样留存，
   由 §3.2 对应的提交统一处理。

## Commit 5 决议（`monarch-ruling-compatibility`）

**D-48 裁断三行走「旁路」，收口在 `finalize_country_decision` 的五个出口。**
§5.5 只说「旧 16 错误码校验成功后再由 `CourtRulingNormalizer` 处理」，没说挂在哪。
放进 `action_validator.py` 会让校验器感知新字段，违反 §5.5「校验器不感知」；
放进 `court_decision_service.py` 则只有朝议链路拿得到，旧单领袖链路拿不到。
最终统一放在 `repair.finalize_country_decision` 的全部五个出口（首轮通过 / 无网关降级 /
传输错误降级 / 修复成功 / 修复失败降级），由一个 `_attach_ruling()` 收口。
没有裁断元数据时**原样返回入参命令对象**，旧链路行为字节级不变——
这是 DoD「附加字段全坏时合法旧 `DECISION` 仍 `COMPLETED`」的实现保证。

**D-49 归一警告沿用 `memo_validator` 的 `TOKEN:字段:值` 词表，并固定发射顺序。**
新词：`NO_RULING_FIELDS`、`UNKNOWN_SEAT:<字段>:<原文>`、`DUPLICATE:<字段>:<席位>`、
`MONARCH_NOT_A_SUBJECT:<字段>`、`CONFLICT:<席位>`、`UNSTATED:<席位>`、
`MISSING_FIELD:RULING_REASON`、`TRUNCATED:RULING_REASON:<n>-><limit>`、`HOLD_DOWNGRADED`。
顺序恒定：无字段 → 采纳行 → 驳回行 → 未知席位 → 按 `MINISTER_SEATS` 顺序的
冲突/未表态 → 理由缺失或截断 → 外部补充警告。顺序固定才能让用例直接断言整个列表，
也让纪要里的警告呈现稳定，不会因 dict 迭代顺序抖动。

**D-50 `RULING_REASON_MAX_CHARS = 120` 放在归一器模块，不进 `CourtConstants`。**
§2 不变量要求「新数值全部来自 `CourtConstants`」，但那条针对的是**影响模拟结果的**数值。
这个上限只影响纪要展示副本，不进入任何判定，与 `court_memos.py` 里的
`ASSESSMENT_MAX_CHARS` 等展示上限同类，放同一层更一致。

**D-51 HOLD 兜底与降级路径也照常附裁断，另补一条 `HOLD_DOWNGRADED`。**
`CourtRulingSummary` 有 `hold_downgraded: bool` 字段，说明设计上「降级了但仍有裁断」
是合法状态。君主把话说了、命令被判违法而降级为 HOLD，这时候**恰恰**最需要留下
他采纳了谁、驳回了谁的痕迹，否则 Commit 7 的信任更新会丢掉整整一回合的证据。

**D-52 修复轮若把三行弄丢，回退用首轮解析结果。**
`_ruling_source(cmd2_parsed, first_parsed)` 按序取第一份带元数据的解析结果。
修复提示词的第 2 条要求「从 ASSESSMENT 到 PUBLIC_MESSAGE 逐行输出」，模型很可能
照做而把三行丢掉。裁断是**君主的意志**，不该因为一次格式修复就凭空消失。

**D-53 修复提示词的第 5 条是条件式追加，`build_repair_prompt()` 本身不动。**
只有首轮确实带了三行时，才在 `repair_user` 末尾追加「原样保留这三行」。
`build_repair_prompt` 的签名与返回值完全不变，`tests/test_repair.py` 里那两条
遍历全部 16 个错误码的提示词断言因此一条都不用改。

**D-54 归一后的裁断写进 `agent_call.parsed_payload`。**
该字段 Commit 3 起就存在，此前只有大臣席位在用（`tests/test_memo_repair.py:108`
只断言大臣路径非空，没有对君主的断言，所以填它是安全的）。君主席位复用同一个字段，
诊断页与纪要就不必为「君主的结构化产物」另开一条通路。

**D-55 `TurnCommandSet` 新增三个只读访问器，不改字段。**
`with_court_ruling()`（`model_copy` 包装，传 `None` 时返回 `self`）、
`adopted_seats`、`rejected_seats`。命令集是冻结的，调用方要么手写 `model_copy`
要么散落地遍历 `dispositions`；两者都会让「状态变更集中在契约定义位置」这条要求失守。

**D-56 ASCII 与中文席位别名分两张表，分隔符扩到 `，、;；/`。**
提示词 E.3 的样例用全角 `｜`，但模型在中文语境里几乎必然会混用顿号和逗号。
别名分表是因为中文别名（`军务` / `军务大臣`）不适用 ASCII 的大小写归一规则，
混在一张表里会让归一逻辑出现只对一半 key 生效的分支。

**D-57 君主波把 `command.court_ruling` 转存到 `session.ruling`。**
`CourtSession` 的 `ruling` 槽位 Commit 4 就留好了但一直是 `None`。裁断挂在命令上
是给执行链路用的，会话上那份是给 Commit 8 的纪要用的，两处都要有值。
旧链路（未带三行）时转存的是 `None`，与 Commit 4 行为一致。

**D-58 顺手修掉三行泄漏进 `PUBLIC_MESSAGE` 的潜在缺陷。**
`PUBLIC_MESSAGE` 原本会把其后**所有**未识别行当作续行吞进正文。三行加进
`_FIELD_KEYS` 之前，君主一旦按 E 模板输出，公开声明里就会混进
`ADOPTED_FROM: ...` 等字样并直接对外展示。属本步引入字段必然触发的缺陷，已随本步修复并加用例。

### 痕迹提醒（Commit 5 新增）

6. **阳奉阴违检测本步不实现。** §5.5 尾句「阳奉阴违只对明确 `REJECTED` 的席位判定」
   所需的 `dispositions` 本步已经产出且可用，但检测逻辑、`TurnPhase.INSUBORDINATION`
   与 `engine/insubordination.py` 属 Commit 8，本步不越界。
7. **理由的纪要副本暂无消费方。** `summary_reason()` 与 `TRUNCATED:` 警告已就位，
   真正把它渲染进 `CourtMinute` 的是 Commit 8。本步只保证官方原文不被截断。

痕迹提醒 4（君主提示词未注入奏报与两条线）本步**部分兑现**：解析与归一已完成，
剩余的「把四份奏报摘要与两条咨询线喂进君主视野」属 §6，顺延至 Commit 6。

---

## Commit 6 `advisory-lines-and-effective-command`

本步落地§8.2（咨询线与越线比对）与§9.2–§9.4（阳奉阴违与官方/实际命令分离）。

| 编号 | 决策 |
| --- | --- |
| D-59 | `FORTIFICATION_LEVEL_MAX = 4` 照抄引擎字面量，不是新平衡数字 |
| D-60 | 阀值与来源任一未知 → 整条线判 `UNKNOWN` |
| D-61 | 军务偏移只碰 `COMMITMENT_RANGES` 三动作，永不碰 `MOBILIZE` |
| D-62 | 只有三门全过且真的掷了骰的席位才留 `ExecutionDeviation` |
| D-63 | 两种偏移无需引擎内部改造，换 `cmd_map` 即物化 |
| D-64 | `Proposal` 字段冻结，软化痕迹落在事件与 `ExecutionContext` |
| D-65 | 重放比对前归一三个与种子无关的身份字段 |
| D-66 | 「实际」口径在 COMBAT 之后、AFTERMATH 之前量取 |

### D-59 — 堡垒上限照抄，不新增平衡数字

§2.9 禁止新增隐藏乘子与未经声明的数值。估算 `FORTIFY` 成本需要知道堡垒封顶，
而 `mobilization.py` 里已经写死了 `>= 4` 这个判断。`court_limits.py` 把它提为具名常量
`FORTIFICATION_LEVEL_MAX = 4` 并注明「镜像引擎字面量」，不是我自己定的新数值。
将来若引擎改封顶，两处必须同步。

### D-60 — 不知道就是不知道

§8.2 明文：`unknown` 状态禁止用 `0` 代替。`_threshold_for()` 因此双向把关：
阀值为 `None`、或来源为 `LimitSource.UNKNOWN`，任一成立就把整条线判为 `UNKNOWN`，
并把 `threshold` 留空、`delta` 置 0。`LineBreach._unknown_carries_no_fake_zero`
在契约层再拦一道。用例 `test_unknown_limit_is_never_faked_as_zero` 盯死这一点。

### D-61 — 军务不抢内政的车道

§9.3 把 `WAR_OVERCOMMIT` 写作「把投入往上推一档」。可 `MOBILIZE` 也带
`commitment` 字段，字面上同样可推。但动员幅度属于 `INTERIOR_UNDERMOBILIZE`
的管辖，两个适配器同时改同一个数会互相抵消、且顺序敏感。因此军务适配器
只处理 `COMMITMENT_RANGES` 里的 `PROBE / ASSAULT / BREAKTHROUGH`，且推完之后
夹回该动作的合法区间，绝不把命令推成旧 validator 会拒的形状。

### D-62 — 掷了没中也要留痕

§2.6：所有降级与偏移都要留痕。但「留痕」不等于「给每席都造一条记录」。
本步的口径：三个门（REJECTED / 低信任 / 高执念）全过才掷骰，掷了就建记录：
中了记 `triggered=True, applied=True`；没中记 `triggered=False` 但 `rng_seed`
与 `rng_roll` 照写，以便事后审计「为什么这回没反」。三门未过的席位根本不掷，
也就不建记录——否则每回合每国固定多出四条噪声。

### D-63 — 两种偏移不需要引擎钩子

开工前预估四种偏移都要改引擎。实际读完消费点后发现：`WAR_OVERCOMMIT`
改的是 `commitment`、`INTERIOR_UNDERMOBILIZE` 改的也是 `commitment`，两者都已经
写进 `effective_command`；只要编排器把 `cmd_map` 从官方命令换成 `effective_command`，
引擎无需任何改动就自然按偏移后的数值结算。真正需要消费钩子的只有两个：
`FINANCE_UNDERFUND`（预算封顶，落在 `mobilization._mobilize_budget`）与
`FOREIGN_SOFTEN`（送达语气，落在 `diplomacy._do_propose`）。
给 `apply_combat` / `apply_hex_combat` 加的 `execution_context` 参数因此是
**诚实的统一入口**，注释里直说明它目前不被消费，不假装实现。

### D-64 — `Proposal` 字段冻结

外务软化需要把「这封照会被语气软化过」传给下游。最直接的做法是给 `Proposal`
加一个字段——但它是 `extra="forbid"` 的旧契约（§2.2 旧契约不得改），且改了会
让旧存档读不进来。因此软化痕迹只落在两处：`diplomacy.proposal_created` 事件的
`numeric_impact`（仅当语气确实软化时才多出两个键，保证默认路径载荷不变），
以及持久化的 `ExecutionContext.diplomatic_delivery`。

### D-65 — 重放比对前先归一身份字段

DoD 要求「同种子重放字节一致」。实测两次同种子跑完整一回合，快照仅有
**两处**差异：`simulation.id`（每次 bootstrap 新生的 UUID）与
`simulation.created_at`（建档墙钟）；实际命令则多一处 agent call UUID。
这三项与随机种子无关，属存档身份而非游戏状态。因此用例在比对前只把这三项
置为哨兵值，**其余字段一个字节都不允许变**。这是口径澄清，不是放水：
归一前的实测已经证明世界状态本身零差异。

### D-66 — 「实际」口径的量取时机

§8.2 要求报告同时保存预计与实际。实际值在 COMBAT 结束后、AFTERMATH 开始前
量取：这条线正好圈住「命令造成的开销」，而把维护费、占领收益、政审等
与命令无关的变动排除在外。若拖到回合末尾才量，大臣会因为 UPKEEP 的粮草消耗
而被误判为「超财政线」。

### 痕迹提醒（Commit 6 新增）

8. **`FINANCE_FOOD` 的预计值恒为 0。** 现有命令层动作（动员/筑垒/调兵/作战）
   没有任何一个直接扣粮，真实粮草消耗发生在 UPKEEP。因此该线的预计口径诚实地
   报 0，实际口径才看得到消耗。这不是「用 0 冒充不知道」：零是算出来的真值，
   不知道才用 `UNKNOWN`。若将来加入耗粮的命令动作，估算器需同步补上。

---

## Commit 7 `trust-readback-and-personnel` 决策记录

### D-67 开区间用 ∓1e18 哨兵，不用 `math.inf`

`SeatPrediction.expected_range` 是 `tuple[float, float]`，会随快照走
`model_dump_json()`。`math.inf` 不是合法 JSON 数值，round-trip 必然失败。
因此定义 `RANGE_OPEN_LOW = -1e18` / `RANGE_OPEN_HIGH = 1e18` 作为开区间哨兵。
`tests/test_prediction_evaluator.py::test_open_range_survives_json_round_trip`
守住这条不变量。

### D-68 `PredictionKind` / `VerdictReason` 是实现级枚举

按 C-04，二者不属于 §4.1 契约枚举，不进 `test_court_models.py` 的穷举断言，
因此后续可以增补成员而不构成契约变更。对照组：`PredictionStatus`（5 个成员）
与 `RulingDisposition`（3 个成员）是契约枚举，本步一个字未动。

### D-69 离散型预测把「预期值」编进 `metric`

`expected_range` 只适合连续量。对于离散判定，预期值直接写进 `metric` 字符串：
`action:ASSAULT`、`treasury:CRISIS`、`government_status:STABLE`。
好处是判定端只做字符串相等比较，不必再维护一张「枚举 → 区间」映射表，
也避免了把枚举序号当数值比大小这种脆弱写法。

### D-70 候补种子用 `outgoing_person_id` 顶替 `replacement_count`

§11.2 字面要求 `sha256(seed | turn | country | seat | replacement_count)`，
但 `CourtState` / `CourtSeatState` 都是 `extra="forbid"`，加字段属于契约变更，
本步不做。改用**离任者 ID** 作为第五段：同一席位连续更替时离任者必然不同，
确定性与防撞号效果等价，且无需改契约。

### D-71 `trust_policy.py` 是信任状态的唯一写入方

`prediction_evaluator.py` 全程只读，产出不可变的 `PredictionVerdict`
（frozen dataclass，不含任何信任数值）。`CourtSeatState.trust`、
`pending_predictions`、`last_readback` 三个字段只在 `trust_policy.py` 内被改写。
这是 §2「状态变更集中」的落地方式，也让「信任不改变任何旧结算数值」可验证。

### D-72 遗忘漂移每席每回合只施加一次，且在判定增减之前

顺序固定为：先把 `trust` 按 `forgetting_rate` 朝初值拉一步，再叠加本回合
命中/落空的增减，最后统一夹进 `[minimum, maximum]`。
若顺序反过来，夹紧会被漂移再次推出界，产生越界残值。

### D-73 被驳回的军务提案记 `INDETERMINATE`，不记 `MISS`

君主驳回后该动作根本没有执行机会，用落空惩罚大臣等于惩罚「没被采纳」而非
「判断错误」。因此 `adopted_disposition` 为 `REJECTED` 时一律
`INDETERMINATE` + `REJECTED_BY_MONARCH`，按 §10.2「不升不降」。

### D-74 没有 `MOBILIZE` 动作的稳定度预测记 `INDETERMINATE`

§10.2 内政口径是「动员导致的稳定变化」。本回合没有动员，就没有可归因的
因果链，记 `NOT_EXECUTED` 的 `INDETERMINATE`，不拿全局稳定度波动栽给内政大臣。

### D-75 外务敌意证据跨回合累积

威胁排序首位是否在观察窗口内敌对，需要跨 `observation_window_turns` 个回合观察。
`_carry_evidence` 让未到期的预测把已经看到的事件 ID 带到下一回合，
窗口关闭时再一次性定论（`WINDOW_CLOSED_NO_HOSTILITY`），避免每回合重复扫历史事件。

### D-76 换人时清空 `last_readback`

回读是「上一任的成绩单」，新人上任第一回合不该背着前任的结论。
§11.2 只写了「本席私有记忆清空」，`last_readback` 属同类信息，一并清空。

### D-77 `check_dereliction(already_replaced=...)` 用显式入参传递本回合已换名单

§10.3 要求同一席每回合最多更替一次。两次人事检查之间的「谁已经换过」
通过显式参数传递，不藏在 service 实例状态里——`PersonnelService` 因此保持无状态，
可安全复用于多国循环。

### D-78 `CourtConstants` 首版数值落在 `court_constants_v1()`，不写进场景

附录 A.4 把「首版数值」分配给 Commit 7。数值以工厂函数形式提供，
**不**写进 `default_world.yaml`（C-06 要求该文件逐字节不动），
也**不**翻 `court_enabled`。`candidate_selection_strategy` 取 `"seeded"`，
是目前 `select_candidate` 唯一实现的策略名；写成字符串而非布尔，是为了给
机制 16（派系）预留扩展位，不是为了现在多一个分支。

---

## Commit 8 `court-minutes-api-sse` 决策记录

### D-79 纪要 ID 确定性生成，用写入层幂等代替去重查询

`minute_id_for = "cm_" + sha256(MINUTE_ID_SALT | sim | turn | country)[:16]`。
同回合同国恒得同一 ID，配合 `CourtMinuteRepo.save_batch` 的 `INSERT OR REPLACE`，
自然满足 §15 DoD「同回合同国只有一份纪要」，而不需要先 SELECT 再判断。
重跑同一回合不会堆出第二份纪要。

### D-80 `build_court_minute` 收显式入参，`seat_results` 鸭子类型

不接 `CourtSessionResult` 整个对象，而是把需要的东西一个个传进来。
两个好处：一是纪要模块不反向依赖决策服务（模块边界）；
二是 `seat_results` 的值声明为 `object`，单测可以用四属性桩代替，
不必构造真实 `AgentCall`。`tests/test_court_minutes.py` 就是这么写的。

### D-81 `turn < 1` 直接报错，不静默夹回

`AdvisoryLineReport.turn` 是 `ge=1`。纪要如果允许 turn=0，下游构造必然报
一个难以定位的 pydantic 错误。因此在入口处就
`raise ValueError("court minutes start at turn 1, got {turn}")`，符合§2「错误要么
被明确处理、要么向上抛」。

### D-82 预测判定在人事更替之前

§10.3 的时序是 `AFTERMATH` 后评估预测、`NARRATION` 开头应用信任、随后人事。
先判后换才能让「旧人因为自己的预测落空而下台」这条因果链成立；
反过来就变成新人替旧人背锅。

### D-83 玩家投影只给信任「档位」，不给原始浮点

§14.1 要求 `court-state` 不返回执念强度、候补池、内部随机值。
本步把「不泄露」做成**白名单**而非黑名单：`project_court_state` 手写构造
`{country_id, schema_version, seats}`，席位只有
`{seat, incumbent_name, trust_band, tenure_turns, last_readback}`。
日后给领域模型加字段不会自动漏到接口上。
`test_project_court_state_never_leaks_internals` 递归扫全树，并断言原始信任值
（0.4242）不出现在任何层级。

### D-84 `rng_seed` / `rng_roll` 在投影层抹掉，库里保留

阵定为 `COURT_REDACTED_DEVIATION_FIELDS = ("rng_seed", "rng_roll")`。
阳奉阴违的随机种子一旦可见，玩家就能反推下回合会不会触发；
但它又是复盘必需的审计信息，所以只在**输出边界**剔除，不从领域对象和
数据库里删。诊断接口（§12.2）仍可查。

### D-85 `court-state` 恒返回 `{"turn", "countries": [...]}`

即使带了 `country_id` 过滤，外层形状不变，只是 `countries` 长度为 1。
前端（Commit 9）不用写两套解析分支，也避免了「单国时返回裸对象」这种
会在国家被消灭后突然变形的接口。

---

## 跨步修正与发现

### D-86 `PredictionVerdict.resolved` 的语义是「非 PENDING」

不是「命中或落空」。`INDETERMINATE` 和 `VOIDED` 也算已结案——它们不会再被重新判定，
只是不动信任。「该不该动信任」由 `status` 本身决定，不由 `resolved` 决定。
写单测时曾按前一种语义断言并失败，此处登记以免后人再踩。

### D-87 修复真实缺陷：`prediction_evaluator.py` 未导入 `MINISTER_SEATS`

`build_predictions` 内部 `for seat in MINISTER_SEATS:` 使用了一个未导入的名字，
**该函数任何调用都会 `NameError`**。因为它在本步之前没有任何用例覆盖，
完全没被发现；新增的 `test_build_predictions_extracts_war_action` 一跑就暴露了。
已在 `from app.domain.court import (...)` 中补上 `MINISTER_SEATS`。
这是本步写测试最直接的收益，也证明「只看 `ast.parse` 绿不等于代码能跑」。

### D-88 候补池不得复用在任者的 `person_id`

`CourtState` 有一条模型级校验：同一个 `person_id` 不能既在席位上又在候补池里
（报错 `appears twice`）。这是对的：否则换人时会把自己换成自己。
场景作者（Commit 10）和测试夹具都必须遵守，此处显式登记。

### 痕迹提醒（Commit 7 / 8 新增）

9. **候补池容量是场景作者的责任（留给 Commit 10）。** 任期配置为 12–24 回合，
   再叠上失职下台，长局下候补池会被抽干，届时 `_replace` 会按设计抛错
   （§11.2：不得生成无名官员）。经验公式：每席候补数
   ≥ `ceil(max_turns / tenure_turns) + 失职余量`。本步不提前写场景数据。
10. **`api/turns.py` 与 `api/_sse.py` 本步未改。** §15 Commit 8 列了这两个文件，
    但 `AdvanceTurnResult` 的四个新统计字段与 SSE 发布已在 Commit 4–6 完成，
    本步复查后确认无需再改；不为了对齐清单而做无意义的改动。


## Commit 9 `court-ui`

### D-89 `courtView.ts` 从面板里拆出纯逻辑

五段分段、奏报排序、徽标判定、回合选取都是纯函数，全部放到不带 JSX 的
`features/countries/courtView.ts`，`CourtMinutesPanel.tsx` 只负责渲染。
理由：`tests/unit/pureLogic.test.ts` 跟着 tsx 跑纯 node，没有 JSX loader；
逻辑写在 `.tsx` 里就测不了。仓库已有先例：`features/countries/bands.ts`。

### D-90 不可见字段在类型层和运行时双层丢弃

`ExecutionDeviationProjection` 不声明 `rngSeed`/`rngRoll`，
`ReplacementRecordProjection` 不声明 `trustAfterReset`；
对应的 `normalizeExecutionDeviation` / `normalizeReplacementRecord` 也只挑白名单字段，
不用 `{...raw}` 展开。口径同 D-83/D-84：**类型白名单比注释可靠，
运行时白名单比类型可靠**（类型在运行时不存在）。
单测直接断言 `Object.keys(d).length === 7`。

### D-91 按实际树落盘，不为对齐文档而搬文件

§14.3 写 `features/turns/TurnController.tsx` 和 `App.css`，
本仓库实际是 `components/TurnController.tsx` 和 `styles.css`。
搬文件会连带改引用、改样式入口，属于“重构已验收代码”，禁止。此处登记偏差。

### D-92 前端自己重排奏报，不信任传输顺序

后端 `_summary_sort_key` 已经排好序，但 JSON 数组顺序在缓存/代理/合并环节都可能变。
`sortMemoSummaries` 在前端再排一次，规则与后端逐字一致（急迫度降序 → 席位顺序 → 称病垫底）。
它是幂等的，重排不会把已排好的序弄乱。

### D-93 回放模式下 `mergeMinutes` 原样返回

`mergeMinutes(existing, incoming, {replay:true})` 直接 `return existing`（同一个引用）。
不是“过滤掉新回合”而是“根本不合并”：只要合并了，日后改排序或改去重都可能把实时数据
漏进历史视图。钩子里另加一道：回放时 `refreshCourtMinutes` 直接 return，连请求都不发。

### D-94 枚举归一化分两档，不一律回退

`codeOf` / `optCode`：未知枚举值**原样透传**，展示层 `humanizeCode` 自会把它变成可读文字。
`enumOr`：只在“未知值会破坏不变量”的地方严格白名单（`LimitSource` → UNKNOWN，`LineStatus` → UNKNOWN）。
理由：把未知成员静默地强转成某个已知成员，比显示一个陌生词危险得多——
把 `OVER` 误显为 `WITHIN` 是在骗玩家。

### D-95 `optNum` 把缺失映射成 undefined，永不映射成 0

额度类字段后端给 `null` 表示“大臣没划这条线”。若回退为 0，界面会写成“上限 0”，
玩家会读成“一分钱也不给”——语义恰好相反。`formatLimitValue(undefined)` 固定输出「未知」，
而 `formatLimitValue(0)` 仍然是 `"0"`。单测同时钉住这两条。

### D-96 SSE 只保留一个兼容事件名

`EVENT_NAME_MAP` 同时监听 `turn.phase_changed`（新）与 `phase.changed`（旧），指向同一个 `onPhase`。
§14.2 明确“新发布端只发前者”，所以这是单向兼容，不是双轨并行；旧名将来可以直接删。

### D-97 收到纪要事件只刷纪要，不刷全局

`court.minute_created` 触发的是专用的 `refreshCourtMinutes()`，不是整块 `refresh()`。
§14.2 明确要求「收到 minute 事件后刷新纪要，不清空当前地图」；走全局 refresh 会让地图与
时间线在每个国家出纪要时闪一次，八国就是一回合闪八次。回放模式下该函数直接 return，
与 D-93 双保险。

### D-98 「朝议」页签不受国家详情请求成败的牽连

其余四个页签都在 `GET /countries/{id}` 的加载门后面，朝议页签移到门外单独渲染。
纪要与席位状态来自另外两个接口，把它们绑在国家详情上，会让详情请求一失败就连纪要也看不了——
而出问题的回合恰恰是最需要查纪要的时候。

### 痕迹提醒（Commit 9 新增）

11. **后端 `/court-minutes` 仍带 `trust_after_reset`。** 前端已双层丢弃（D-90），
    但数据还是上了网络。要从源头剔除需改 `_projections.py::project_court_minute`，
    同 `COURT_REDACTED_DEVIATION_FIELDS` 那一套做法。属后端，不在 Commit 9 范围。
12. **前端套件在本仓库沙盒内跑不了。** 无网络、无 `node_modules`、无 `tsx`；
    Node 24 原生 TS 剥离也不行（ESM 不做无扩展名解析，报 `ERR_MODULE_NOT_FOUND`）。
    本仓库从不声称前端套件已绿；验证靠使用方本地 `npm i` 后手动跑。

## D-99  候补池大小公式

**决策**：每席候补数量 = floor(turn_limit / tenure_turns) + 失职余量(1)。
**计算结果**：WAR=5, FINANCE=4, FOREIGN=5, INTERIOR=4, MONARCH=3。
**理由**：在第 `tenure_turns` 的整数倍才会发生一次正常换届；以 50 回合为例，WAR 在 12/24/36/48 共需四位接任者，再留一位失职余量，故候补数为 5。原先写成 ceil 与给出的结果不一致，现纠正为可执行公式。

## D-100  `_courts_from_seeds()` 放在 world.py 而非 loader.py

**决策**：初始化逻辑放入 `WorldState.from_scenario`。
**理由**：和其他常数初始化（economy/military/…）一致；加载器不应包含运行时属加载器逻辑。

## D-101  MONARCH 候补必须携带 monarch_persona

**决策**：`CourtPerson` Pydantic 模型要求所有 MONARCH-eligible 人物均必须有 `monarch_persona`，候补也不例外。
**理由**：加载器只对在任者做跨模型校验，候补候选中时则自然承继其 persona。

## D-102  court_enabled=false 时在验证后屁去 courts/court_constants

**决策**：在 `_validate_court_seeds` 运行完成后（含不存在国家检测）才屁去 courts/court_constants。
**理由**：`test_court_seed_for_unknown_country_is_rejected` 检测数据流廷性，不应违反。

## D-103  CourtSeed → CourtState 初始化在 bootstrap 内完成

**决策**：`from_scenario` 调用 `_courts_from_seeds()`，信任初始値使用 `court_constants.trust.initial`。
**理由**：bootstrap 后立即生成回合 0 快照，必须包含完整 CourtState，否则朝议约束永远为 0。

## D-104  `_SCENARIO_TEMPLATE` 不得使用 `{{` 占位符

**决策**：测试模板是普通字符串非 f-string，花括号须单层。
**理由**：f-string 中 `{{` → `{`；普通字符串中 `{{` 原样写入 YAML，YAML 解析器把它当作嵌套 flow 映射的键报错“hashable key”。

## D-105  Region.geometry 是必填字段

**决策**：测试模板内地区必须提供 `geometry: [[x,y],...]`，少于 3 个点则 Pydantic 验证失败。
**理由**：`Region.geometry` 定义为 `Field(min_length=3)`；`_backfill_hex_coordinates` 只回填 `hex_cells/hex_center`，不回填 `geometry`。

## D-106  executed_commands 表存放所有命令

**决策**：`executed_commands` 不是朝议专属表，court_enabled=false 时也会有记录。
**理由**：该表存储每一个生效命令的历史（包括单领袖命令）。朝议专属审计记录在 `court_minutes` 表。

## D-107  gen_court_yaml.py 替代手写种子

**决策**：用脚本生成 8 国内容并追加到 default_world.yaml，降低手写错误风险。
**理由**：248 个 CourtPerson 对象手写难度过高，且不同国家的 MONARCH 人格必须与 Country.persona 一致。

## D-108  court_enabled 在 default_world.yaml 中保持 false

**决策**：直到 fail=0（全部环境依赖均就绪）再翻 `court_enabled` 开关。
**理由**：§17.3 明确限制，test_health.py 等 3 个测试不能在河繹环境运行。

## D-109  四席机器模板只保留一个提示端真源

**决策**：新增 `app.agents.memo_prompt_contract`，由正式提示词与一次修复提示共同读取四席逐字模板、硬格式规则和末尾提醒；测试逐席把模板字段序与 `MEMO_FIELDS_BY_SEAT` 对账。

**理由**：2026-08-08 运行证明“字段名同源、字段值形状另写一套”仍会漂移。`gold=`、`commitment=`、`turns=/verdict=` 等形状本身就是外部契约，不能再用泛化 `<…>` 或中文自然语言代替。

## D-110  修复轮必须重贴完整模板并无条件固定 SEAT

**决策**：仍只修一次、仍禁止改战略；但修复提示必须重贴该席全部字段、固定顺序和精确复合字段形状，并无论首错类型都再次写明固定英文 `SEAT`。

**理由**：旧修复提示只列最小必填字段，修复复合字段时反而把正确英文席位改成中文官名，造成二次损坏。

## D-111  不为错误提示词增加中文席位别名

**决策**：`memo_parser.seat_of()` 继续只接受四个英文枚举值，不新增“兵部尚书/户部尚书/鸿胪寺卿/民政尚书”等别名。

**理由**：输入契约本来就固定英文值；放宽解析会掩盖提示端回归，并让审计数据产生双重方言。

## D-112  D-108 已被后续放量状态取代

**决策**：以交付包当前 `scenarios/default_world.yaml` 为准，`court_enabled: true`；D-108 只保留为当时历史门槛，不再代表当前运行状态。

**理由**：本次真实运行已经走正式五席朝廷链路，继续按 D-108 判断会误诊为“功能尚未启用”。

## D-113  随机世界在前端材料化完整五席种子

**决策**：`buildHexScenario()` 在地图、国家与人格生成完成后，调用纯函数材料化 `court_enabled`、`court_constants`、每国五席在任者及按任期计算的候补池；预设快照也由同一函数幂等兜底。

**理由**：随机世界 JSON 从浏览器直传 loader。后端不能在加载后偷偷伪造朝廷状态，否则场景契约、可复现性与审计都失效；完整种子使随机世界与默认世界走同一五席引擎路径。

## D-114  随机候补只能使用已登记的人格词典

**决策**：随机人格的 belief key 与 temperament tag 仅取自 `seat_persona_text` 已登记词典；随机君主称谓使用中性头衔。

**理由**：未登记键虽有兜底文案却会把个性降级成泛化描述；且随机国家没有可推断的性别信息，不能据此生成带性别的君主称谓。

## D-115  删除模拟的表清单由持久化层集中维护

**决策**：将所有 `simulation_id` 从属表与删除辅助函数置于 `persistence.database`，API 在同一事务中调用；测试从 DDL 自动核对表集合。

**理由**：v2.0 新增的 `executed_commands` 与 `court_minutes` 曾未列入 API 私有清单，删除世界会留下孤儿审计数据。将契约靠近 DDL 可防止迁移后再次遗漏。

## D-116  第一步收口取文档与未登记升级的并集

**决策**：Step 11 不回退程序已落地、但施工文档未写明的升级，只把它们登记进并集口径后收口。保留项包括：`memo_prompt_contract` 单一真源（D-109）、主提示护栏、四席公开全局地图、`court_enabled: true`（D-112）。配套修正：独立段头匹配 `[CONSTRAINTS]`，`ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL` 从 2400 调到 3000；补三个验收脚本；`pureLogic.test.ts` 改用 `node:test`；朝议 e2e 用静态夹具实装，不再 `test.skip`。

**理由**：护栏与地图已经进入真实运行语料。若按旧断言删掉它们，会把已生效的信息边界与注入防护一并拆掉。预算常量只用于展示，必须覆盖实测最大值（外务 2496）。D-109 的题旨保持「机器模板单一真源」，接线与启用门槛改记本条，避免覆盖已发生的运行修复。

## D-117  内政欠账兑现点落在 UPKEEP 最前，且决策副本与权威世界各跑一次

**决策**：`apply_deferred_domestic_effects()` 由 `turn_orchestrator` 在 UPKEEP 阶段**最前**调用，早于 `economy.apply_upkeep()` 的税收与人口结算；并且在阶段 B 的决策副本 `world_for_decisions`（紧跟 `apply_god_events` 之后）与阶段 C 的权威世界各调用一次。

**理由**：先掉稳定度、再按新稳定度征税，欠账才真的有代价；反过来先征税会把惩罚凭空延后一整回合。只改阶段 C 会让朝议读到的稳定度比实际结算结果高一截，直接违反 §3.2/G1「大臣看到的就是本回合结算后的世界」。副本是 `deepcopy`，在其上兑现不会污染权威快照。

## D-118  A0 同时补齐 ExecutionContext → WorldState 的欠账接线

**决策**：A0 除了新建兑现点，还在 `turn_orchestrator` 的阳奉阴违段把 `ExecutionContext.deferred_domestic_effects` 按 `country_id` 字典序、按 `effect_id` 去重写入 `world.deferred_domestic_effects`。

**理由**：施工文档 §一 把 `insubordination.py:305` 记为「唯一生产点」，但实测它只往 `_Workspace.deferred` → `ExecutionContext` 写，**全仓库没有任何一处写过 `WorldState.deferred_domestic_effects`**。即生产端与消费端双方都断了。若 A0 只添消费点，容器永远为空，兑现点是死代码，DoD「T+1 掉 0.02」无法成立。该接线只动 A0 已授权的 `turn_orchestrator.py`，不跌入 `agents/`、`api/`、`frontend/`。`effect_id` 去重是为了同一回合重试不把同一笔欠账排两次。

## D-119  兑现函数增可选 `seq_start`，事件计入 `phase_results["UPKEEP"]`

**决策**：签名为 `apply_deferred_domestic_effects(world, turn, seq_start=0)`；返回 `(world, events)`；兑现事件数计入 `phase_results["UPKEEP"]`。

**理由**：契约 §5.6 写的 `(world, turn)` 仍可原样调用（第三参数有默认值）。但本阶段会发领域事件，而同回合 `sequence` 必须全局递增才能确定性回放；不接 `seq_start` 就只能从 0 重开，与 `economy.apply_upkeep` 的序号碰撞。事件归入 UPKEEP 计数是因为它确实发生在 UPKEEP 阶段内；容器为空时增量为 0，旧路径计数不变。

## D-120  欠账一视同仁：不按 `reason_code` 分支，无主欠账照样出队

**决策**：兑现逻辑只认 `stability_cost` 与 `shortfall_manpower` 两个数值字段，对 `reason_code` **不写任何 if 分支**；事件统一为 `domestic.deferred_effect_applied`，可见性统一为 `restricted([country_id])`；`country_id` 在 `world.countries` 里不存在（已出局/已删）时不发事件但照样出队；只兑现 `apply_on_turn == turn`，不写 `<= turn` 兜底。

**理由**：朝廷层后续会往同一容器塞 `reason_code="BROKEN_PROMISE"`，任何枚举式分支都会静默吞掉它。可见性取本国可见，与 `court.deviation_applied` 一致：欠账来由是本国朝堂内部的阳奉阴违，对外只应表现为稳定度数字变化，且单一可见性不需要按 `reason_code` 分支。无主欠账不出队会永远卡在容器里反复重试。回合只由 `current_turn + 1` 单步推进、生产端一律写「命令回合 + 1」，因此不存在过期欠账；写 `<= turn` 反而会把潜在的回合推进 bug 悄悄吃掉。

## D-121  A0 新基线命名为 BASELINE_A0

**决策**：A0 单独更新测试基线并命名 `BASELINE_A0` = `pass=887 fail=0 skip=3`（详 `docs/BASELINE_A0.md`）。此后文档里的「877 全绿」一律读作「`BASELINE_A0` 全绿、`fail = 0`」；新断言**不得把 877 或 887 写死**。

**理由**：数字写死在断言里会使每个新增用例都变成一次全局回归修改。实测下旧 877 条零回归（默认容器为空，兑现点空转），增量全部来自 A0 新增的 10 条用例，因此本次基线更新是纯追加。

## D-122  世界层容器的席位可见性一次性登记，31 条字段路径

**决策**：`domain/visibility.py` 以 `CIV_VISIBILITY` 声明世界层十一个容器的 31 条字段路径与可见席位，由 `register_world_layer_visibility()` 在 `bootstrap_registries()` 内一次性登记；`visible_to()` 对**未登记**路径返回 `False`，不抛异常；朝廷层容器（`country_tech`、`country_policy`、`relation_ledger`）一条都不登记，留给 B。

**理由**：契约 §4.5 要求可见性是数据而不是代码分支，登记表才能让 B 的席位提示词渲染器直接查表。未登记返回 `False` 而不是抛错：A1 阶段 B 侧字段尚未登记，抛错会让 B 的每一次渲染都炸在半路；返回 `False` 的失败模式是「少给一条情报」，可回滚、可观测，而抛错的失败模式是整场朝议中断。`works_queue.progress` 故意不登记，理由见 D-123。

## D-123  `WorksOrder.progress` 不进可见性表：它是派生量

**决策**：`works_queue` 只登记十个字段，`progress` 不登记、也不作为独立字段维护；进度由 `industry_invested / industry_required` 现算。

**理由**：契约 §4.1 的 `WorksOrder` 同时列出 `industry_invested`、`industry_required` 与 `progress`，三者存在冗余。把派生量也持久化就有了两个真源，A4 推进队列时任何一处漏更新都会让快照自相矛盾，而这种不一致在回放里极难定位。只留分子分母，进度永远自洽。

## D-124  `ResolvedValue` 保持五字段，`raw_value` 由 `clamp_payload()` 现推

**决策**：`ResolvedValue` 不加第六个字段 `raw_value`；`clamp_payload()` 按 `resolve()` 内部同一顺序重算 `(base + Σadd) × Πmul` 得到 `raw_value` 再输出。

**理由**：`ResolvedValue` 是 `frozen=True` 的五字段模型，契约 §4.3 的字段表就是五个。多存一个可推导的浮点数，等于要求两处浮点运算逐位相等；一旦 A6 调平改了乘加顺序，存量快照与现算值就会出现末位差，而这种差异会以「钳制标记忽然翻转」的形式暴露，极难归因。现推保证钳制载荷与实际解析走的是同一条算式。

## D-125  `MilitaryAction` 增补 `BLOCKADE`，成为 11 个成员

**决策**：`MilitaryAction` 增加 `BLOCKADE`，`target_id` 取 `route_id`；基线用例 `test_military_action_enum_covers_ten_values` 的硬编码 10 随之更新为 11。

**理由**：契约 §4.1 明列 `BLOCKADE`，A5 的封锁重算需要它作为合法军事动作落到命令层。基线测试把成员数写死为 10，本次改动使其变红——这不是回归，是断言把「当前有几个枚举值」误当成了不变量。更新数字而仍在用例名里保留数量，是为了下一次增补同样能被立刻发现。合法动作清单与渲染在 B 的 `court_state_compiler.py:928`，故发出 `X-A-4`。

## D-126  `bootstrap_registries` 与 `reset_registries` 同住一处，且 bootstrap 幂等

**决策**：`engine/registry_bootstrap.py` 提供 `bootstrap_registries()` 并**再导出** `domain/modifiers.reset_registries`；`bootstrap_registries()` 先查 `PROVIDERS` 与 `_FACILITY_GATES`，已登记则跳过，不依赖 `register_provider` 自身的去重。

**理由**：`register_provider` 对重复登记**抛异常**（这是刻意的：静默覆盖会让一整类修正凭空消失），而 `register_facility_gate` 是无脑追加。编排器每回合都调 `bootstrap_registries()`，若不先自查，第二回合必炸、闸门表则会线性膨胀。登记与清表放在同一模块导出，是为了测试夹具只需 import 一处；否则夹具很容易只清一半，残留会让下一个用例静默命中别人的修正栈。

## D-127  `MAX_TURNS_LIMIT` 定义留在 `constants.py`，`models.py` 用惰性导入校验

**决策**：`MAX_TURNS_LIMIT = 1000` 定义在 `domain/constants.py`；`Simulation.max_turns` 不写 `le=MAX_TURNS_LIMIT`，改为在 `field_validator` 内做**函数级** import 后比较。

**理由**：实测依赖方向是 `constants.py → court.py → models.py`，`models.py` 在模块顶层 import `constants` 会形成真实循环导入（已验证会炸）。约束值只应有一个真源，所以不复制常量；把 import 推迟到校验执行时，既保住单一真源又不成环。`scenarios/loader.py` 位于依赖链下游，可以直接写 `le=MAX_TURNS_LIMIT`。

## D-128  `turn_modifiers(world, turn)` 是「一回合一次、全相复用」的唯一通道

**决策**：`domain/modifiers.py` 增加按模拟记忆的 `turn_modifiers(world, turn)`（键为 `(simulation.id, turn)`，每个模拟只保留最近一回合），由 `reset_registries()` 连带清空；编排器在 UPKEEP 调用一次并把长度记入 `phase_results["CIV_MODIFIERS"]`，A2–A5 的钩子内部一律经由它取修正栈，不直接调 `collect_modifiers`。同时确定：四个 civ 钩子排在 `economy.apply_upkeep` **之前**；DECISION 三波之后的两个钩子拆成**两个先后串行的循环**而不是一个按国循环。

**理由**：契约 §〇 要求修正栈「一回合一次、全相复用」，但六个世界层钩子的签名冻结为 `(world, turn, seq_start)`，没有传递修正栈的形参，而编排器在 A1 之后冻结——若不在 A1 解决，A2 起每个钩子只能各自重采一遍，既违反契约，又让同回合内不同相位看到不同的修正栈。选择记忆化而非「抛异常」或「返回空表」：钩子仍可脱离编排器单测，且失败模式永远不是一份静默的空修正栈。只留最近一回合，是为了让缓存不随回合数增长。civ 钩子先于 `economy.apply_upkeep`，是为了让 A2 的逐格聚合在**同一回合**就被 v1 经济消费掉，否则每笔税收都要迟到一回合。两个循环拆开，使「所有国家的拨付都早于任何一次国策改弦」这条 §4.4 次序在**全局**成立（强于逐国成立）：合成一个循环时，甲国的国策改弦会排在乙国的拨付之前，乙国于是提前吃到下一回合的国策——这个错在单国场景下永远测不出来。

## D-129  决策副本不镜像 civ 钩子（已知代价，留待裁断）

**决策**：阶段 B 的决策副本 `world_for_decisions` 仍只重跑 `apply_deferred_domestic_effects` 与 `economy.apply_upkeep`（既有行为），**不**把四个 civ 钩子镜像进去；该现状由 `test_civ_hooks_are_not_mirrored_onto_the_decision_copy` 锁定，改动它必须是一次自觉的决定。

**理由**：施工文档 §〇 的回合图没有要求镜像，A1 不做未授权的编排器改动。已知代价：等 A2 让 `apply_cell_taxation` 真的往库房写钱，大臣在同一回合看到的库房会少掉本回合税收，与 §3.2/G1 的字面要求有出入；但 §5.4 的 `available` 取权威世界的 `treasury`，不会超发也不会出现负库房，受影响的只是大臣**请求**时的判断依据。之所以不顺手加上：决策副本先于权威世界运行，而 D-128 的缓存以 `(simulation.id, turn)` 为键，副本先落键会让权威世界命中**副本采到**的修正栈——真要镜像，必须同时给缓存加上世界身份判别。此事影响 A2 的行为口径而编排器已冻结，故记录在案并上报，不由 A 单方面决定。

## D-130  旧快照补键分两张表：`_LEGACY_COURT_DEFAULTS` 不动，另立 `_LEGACY_CIV_DEFAULTS`

**决策**：`persistence/snapshots.py` 新增独立的 `_LEGACY_CIV_DEFAULTS`（§4.2 的十一个键），`load_world` 依次遍历两张表补默认值；`_LEGACY_COURT_DEFAULTS` 一个键都不加。

**理由**：`is_legacy_snapshot()` 的实现是「`_LEGACY_COURT_DEFAULTS` 里有任一键缺失」。把 civ 的十一个键塞进同一张表，会把这个谓词的含义从「前朝廷时代快照」悄悄改成「前世界层时代快照」，于是所有朝廷期快照都会突然被判定为 legacy。分表使补键能力可以扩展而谓词语义不变，并由 `test_is_legacy_snapshot_still_means_pre_court` 永久看住。

## D-131  `TerrainYieldSpec` 四个字段必填但可空

**决策**：`food`、`industry`、`gold`、`facility_slots` 四项均为「必须出现、允许为 null」；`.get(YieldType.STRATEGIC)` 返回 `None`。

**理由**：地形产出表是 A6 调平的主战场，A1 只能留空位。若给默认值，漏填的地形会静默拿到一个看似合理的数字，调平时无从分辨「填过的 0」与「忘了填」；若整个字段可省略，YAML 里少一行也不会被发现。必填保证遗漏立刻报错，可空保证 A1 能诚实地表达「尚未标定」。`STRATEGIC` 没有对应字段，取值返回 `None` 而不是 0，因为战略资源不是产出量纲。

## D-151  术语词典同时接受扁平点分键与嵌套段，冲突时扁平胜并告警

**决策**：`agents/lexicon.py` 查词时先查扁平键（`facility.GRANARY.name`），未命中再按点拆成路径查嵌套字典；两边都有且值不同时取扁平值，并记一条 `LEXICON_AMBIGUOUS` 警告。术语 id 内禁止出现点（`_ID = r"[A-Za-z0-9_-]+"`）。

**理由**：`lexicon.yaml` 是人手写的，YAML 作者两种写法都会用，只支持一种会让另一种静默失效——而术语失效的表现是「提示词里出现 `facility.GRANARY.name` 这个键本身」，不报错、不崩溃。冲突时不静默 last-wins：字典合并顺序取决于文件内部顺序，「改了一处没生效」是最难查的一类 bug。id 禁点是为了让两种形式之间保持双射；否则 `a.b` 当 id 时两边无法互推。

## D-152  体量基线断言用 ±5% 宽容带，不用逐字相等

**决策**：`tests/test_seat_prompt_baseline.py` 的 `BASELINE_TOLERANCE = 0.05`，判定为 `abs(actual - baseline) <= max(1, round(baseline * 0.05))`。但「君主总量不超 `TOTAL_BUDGET`」、「基线状态下不得发生裁剪」、「文明层余量 ≥ `MIN_CIV_HEADROOM_TOKENS`」三条是**硬墙，不带宽容**。

**理由**：提示词内容依赖 `scenarios/default_world.yaml`，而那个文件在 B 的禁改清单上、却正好在 A 的改动路径上（A2 还要给 `hex_cells` 补 `cell_state` 种子）。逐字相等的后果是：A 改一个国名就能把 B 的测试弄红，而这种红不携带任何信息，只会训练后人把它改掉。而真正要拦的「某个 commit 往提示词里加了一整段」是几百 token 量级，早就突破 5%。

## D-153  B 的测试不得往全局可见性注册表写哨兵

**决策**：`tests/test_court_civ_views.py` 只断言**已登记路径**与未登记路径的可见性，不向 `domain/visibility.py` 的 `_REGISTRY` 注入任何测试专用字段；测碰撞语义的两个用例必须先调 `register_world_layer_visibility()`。

**理由**：`_REGISTRY` 是**进程全局**的，`tools/run_tests.py` 在同一进程里按**字母序**跑完所有文件。B0 当场就踩了这个坑：单跑本文件时注册表是空的，于是「重复登记应报错」那个用例因字母序靠前而先跑，没报错（路径本来就未登记），反而把一份**错的席位集**写进了全局表，进而弄崩了幂等性用例。「`register_visibility` 会先报错再写入，所以不可能污染」这个假设只在**路径已登记**时成立。可见性表是跨测试文件的共享可变状态，往里写东西等于让 B 的测试去污染 A 的测试。

## D-154  `MIN_CIV_HEADROOM_TOKENS = 400`

**决策**：君主提示词必须始终给文明层留不少于 400 token 的余量，由 `test_civ_layer_headroom_is_still_available` 看住；已登 `docs/BALANCE_LEDGER.md`。

**理由**：B0 实测余量是 `6000 - 4788 = 1212`。门槛不取 1212（那会让 B1 第一行就变红，B1–B4 吃掉余量本来就是计划内的），也不取 0（那就等于没有护欄）。400 大约是一个中等段落的体量：撞到它时还有周转余地去走契约的超预算救济顺序（删账 → 缩词典 → 重分 `SECTION_BUDGETS` → 最后才抬 `TOTAL_BUDGET`），而不是等 `PromptBudgetExceeded` 在跑局中炸开。

## D-155  基线夹具只得有一份，住在 `tests/`

**决策**：`tests/_court_baseline_fixture.py` 是建世界、造奏报、渲提示词的**唯一**夹具；`tests/test_seat_prompt_baseline.py` 与 `tools/smoke_seat_prompt.py` 都从它导入。开发脚本反向导入 `tests/` 可以接受（两者都不进运行时）；把假奏报写进 `app/` 不可以。

**理由**：测试冻结数字、工具重测数字，两份独立的奏报夹具必然漂移，结果是「工具说 4900、测试说基线 4788，两边都没错」——对一道基线护欄而言，最坏的失效模式恰好就是**重测程序不可复现**。夹具是测试数据，不得进生产包。

## D-156  术语兜底三档链，且返回值永不为空

**决策**：`term_for()` 按 `lexicon` → `BUILTIN_TERMS` → 术语键本身 三档兜底；若键本身也是空串或纯空白，返回常量 `EMPTY_KEY_TERM = "<lexicon:empty-key>"`。每一次兜底都记一条警告（`LEXICON_MISS_BUILTIN` / `LEXICON_MISS_KEY` / `LEXICON_MALFORMED_KEY` / `LEXICON_EMPTY_VALUE`）。永不猜词、不翻译、不从 id 拼中文。

**理由**：术语出现在提示词与前端文案里，返回空串会弄出「建造了一座 」这种句子：既不报错，也没人能从文案重建出到底丢了什么。返回键本身虽然丑，却是**可诊断**的。B0 当场 `lexicon.py` 自己就违了这条：`term_for("")` 兜到 `key` 而 `key` 就是空串，所以才多了 `EMPTY_KEY_TERM` 这一档机器标记。兜底不是错误，但不能静默。

## D-157  `BUILTIN_TERMS` 只覆盖 A1 已冻结的两个枚举，且用中立词

**决策**：内置词典只给 `FacilityKind`（五项）与 `StrategicResource`（七项）共 12 条；时代 / 国策 / 技术 / 史册**故意不给内置词**。`WORKSHOP` 译作「作坊」而非「工厂」。

**理由**：内置词的唯一正当理由是「这个 id 永远存在、不随规则包变」——只有那两个 A 侧冻结枚举满足。时代与国策的 id 由 `tech.yaml` / `policy.yaml` 定义，给它们内置词等于把规则包的内容硬编进代码，也把第三条时间线锁在门外。`enums.py` 自己的注释就写着「称谓（工坊/工厂）走 lexicon.yaml 的术语键，这里只有中立 id」；内置词是兜底，它必须在**任何时代**都不至于荒谬，所以取年代最中立的词；青铜时代出现「工厂」比没有词更糟。

## D-158  前端枚举契约改由测试强制，而不是靠注释

**决策**：`frontend/src/types.ts` 补上 `MilitaryAction` 的 `BLOCKADE`（A1 的 D-125），并新增 `frontend/tests/unit/courtCivScaffold.test.ts`：该测试**直接读 `backend/app/domain/enums.py`**，逐字（含成员顺序）比对七个联合类型。

**理由**：`types.ts` 的文件头早就把「与 enums.py 逐字一致」写成了契约，但没有任何东西强制它，于是 A1 加的 `BLOCKADE` 在前端漏了一个整 commit 都无人发现——这就是「靠注释维护的契约」的真实寿命。选择读 Python 源文件而不是在前端再拄一份枚举清单：拄一份的话，两份手抄会一起错。同时不动 `src/api/normalize.ts`（测试也看着这一点）：文明层字段只声明形状不接线，缺失保持 `undefined`，兼容模式的输出才能逐字不变。

## D-159  G-6（一局 = 一朝）当前被情境数据违反，记录而不绥靖（→ `X-B-1`）

**决策**：`test_g6_one_game_one_reign_is_unmet_in_default_scenario_pending_x_b_1` 断言**当前的违反事实**（`monarch_tenure < max_turns`，实测 24 < 50），并在 docstring 里写好 A 落地 `X-B-1` 后要换上的正向断言。该用例会在 `X-B-1` 落地时**按计划变红**。

**理由**：G-6 要求 `tenure_turns_by_seat[MONARCH] ≥ max_turns`，并明确说只能改情境数据修正；而 `scenarios/default_world.yaml` 在 B 的**永不触碰**清单上，B0 因此无权修。三种处理中：不写测试（违反会静默活到某个真实跑局里换君）、写正向断言（交一个红的测试，违反交付纪律）、断言现状并标注待办——只有第三种既保住绿树、又使这个缺口无法被遗忘。此做法有先例：A1 自己的 `test_classical_clamp_bounds_are_still_unset_until_a6` 就是同一种写法。

## D-160  奏报字段表按文明层分叉，而不是就地扩表

**决策**：`memo_parser.py` 保留原有的 `MEMO_FIELDS_BY_SEAT`（内政 10 字段）不动，另立 `CIV_MEMO_FIELDS_BY_SEAT`（内政 13 字段），并以 `memo_fields_for(seat, *, civ_enabled=False)` 作为唯一取表入口。协议段、提醒段、校验器一律走这个入口。

**理由**：内政的三行新字段只有在机制 11 上线时才存在事实源。若就地把内政表扩到 13 字段，兼容局（`ruleset_id` 为空）的 `[OUTPUT_PROTOCOL]` 会凭空多出三条“请填 PROPOSED_WORKS”的指令，而那时候仪表盘上没有任何可营造格键——等于要求模型凭空编格子。分叉表让“字段数 = 事实数”这条不变量在两种模式下都成立，代价只是多一个函数入口。

## D-161  `civ_enabled` 只有一个真源，逐层往下传

**决策**：文明层开关的唯一判定点是 `domain/court_ruleset.civ_enabled(world)`。它的结果写进 `CourtViewPackage.civ_enabled`，再由呈现层（`seat_prompt_renderer`）与校验层（`MemoContext.civ_enabled`）读取。渲染器与校验器一律不自己去看 `world.ruleset_id`。

**理由**：判定点一多就会漂。呈现层若自己判一次、校验层再判一次，两处判据只要有一处写错（例如一处看 `ruleset_id` 非空、另一处看规则包能否加载成功），就会出现“提示词让填、校验器判非法”或反过来的错位，而这类错位在日志里表现为模型不听话，极难归因。单真源让错位变成不可能，而不是变成待测项。

## D-162  规则包读取带缓存，加载失败退默认值而不是抛

**决策**：`domain/court_ruleset.py` 用模块级 `_RULESET_CACHE` 按 `ruleset_id` 缓存，`court_ruleset(world)` 捕获 `(RulesetError, OSError)` 后返回 `None`，各读取函数在 `None` 时返回默认常量；另给 `clear_court_ruleset_cache()` 供测试用。

**理由**：这些值（营造上限、封锁列举上限）只用于**提示词呈现**，不参与结算。为一个呈现参数让整局崩掉是不划算的：缺文件时退默认，最坏后果是内政少提请一项营造；而抛异常的后果是一局作废。缓存则是因为每回合每席都要读一次，规则包在一局内不变。真正需要“缺文件就炸”的是 A 侧的结算路径，那不在本文件的职责里。

## D-163  本回合可提请营造数上限取 3

**决策**：`DEFAULT_MAX_PROPOSED_WORKS_PER_TURN = 3`，可由规则包 `max_proposed_works_per_turn` 覆盖；超出的项按 `(priority, order_id)` 排序后丢弃并报 `DROPPED_OVER_LIMIT:PROPOSED_WORKS:<item>`。

**理由**：上限存在的目的不是模拟国力，而是控制两件事——君主朝议段的体量，以及内政越权的幅度。3 项时君主段里内政的三行新内容实测 286 token，仍在 `COURT_MEMOS` 预算内；放到 5 项以上，君主段会挤压 `LEGAL_ACTIONS`。数值本身没有史实依据，故记在 `BALANCE_LEDGER.md` 里等长局数据再调。

## D-164  封锁目标列举上限也取 3，且与营造上限分开配

**决策**：`DEFAULT_MAX_BLOCKADE_TARGETS_LISTED = 3`，规则包键为 `max_blockade_targets_listed`，与营造上限各占一个槽。

**理由**：两者约束的是不同席位的不同段落（内政仪表盘 vs 军务 `LEGAL_ACTIONS`），预算压力互不相干；共用一个键会让调平衡时被迫连坐。当前 `scenarios/rulesets/classical/manifest.yaml` 里该键为 `~`，即走默认值。

## D-165  可研清单为空时呈现 NONE，并把“没有事实源”明写出来

**决策**：`researchable_tech_ids` 为空集时，仪表盘不写“可研清单：NONE”了事，而是写明本步骤没有可研清单这个事实源；校验器对任何非 NONE 的 `tech` 值报 `UNAVAILABLE_FACT:RESEARCH_FOCUS.tech` 并把 `share` 归零（`ZEROED:RESEARCH_FOCUS.share:<v>->0.0`）。

**理由**：`tech.yaml` 要到 B2 才落地。空集有两种读法——“本朝无科技可研”和“本步骤还没有科技这回事”——前者会让模型合理地推断“那就别提学政”，后者才是真相。把话说全，模型才不会用编造的科技 ID 去填空；把 `share` 归零，则保证内政不会在没有研究对象的情况下预留出一笔钱。

## D-166  同格重复提请留先者

**决策**：`PROPOSED_WORKS` 中出现重复格键时保留先出现的一项，其余报 `DUPLICATE_CELL:PROPOSED_WORKS:<cell>` 后丢弃。

**理由**：内政自己写的 `priority` 顺序就是它的意图顺序，留先者等于尊重它的排序；留后者则相当于让末尾覆盖开头，模型无从预期。此处不做“合并成一项”的聪明处理——那会凭空造出一个内政没写过的营造请求。

## D-167  可营造格键行截断到 12，但必须打印真实总数

**决策**：`INTERIOR_BUILDABLE_CELLS_LISTED_MAX = 12`。超出时只列前 12 个格键，并在同一行注明“共 N 格，此处只列前 12 格”。

**理由**：格键行的长度随国土膨胀，不截断则内政提示词体量随疆域线性增长，长局必然撞 `TOTAL_BUDGET`。但只截断不报总数是在造假事实：模型会把这 12 格当成全部可营造格，从而在国土扩张后依然只盯着老地方。列表可以省略，基数不能省略。校验器的白名单仍是完整集合（不受 12 的影响），所以内政若提请第 13 格之后的合法格，不会被误判非法。

## D-168  `POST /api/simulations` 覆盖 `ruleset_id` 前先加载一次规则包，加载失败回 400

**决策**：X-A-5 的覆盖走 `sc.model_copy(update={"ruleset_id": ...})`，但在覆盖之前先调 `load_ruleset_by_id(body.ruleset_id)`；抛 `RulesetError`/`OSError` 时返回 400。`body.ruleset_id` 为 `None` 时完全不碰情境里的值。

**理由**：`scenarios/loader.py` 里的规则包校验只对情境文件里写的 `ruleset_id` 生效，API 覆盖这条路径绕过了它。不自己补上校验的话，一个拼错的 id 会一路活到跑局中途才炸，而那时快照已经落库、局面已不可复现。快失败比晚失败便宜。注意这与 D-162 的“加载失败退默认”不矛盾：D-162 管的是每回合的呈现参数读取（不该为呈现炸局），这里管的是建局入口的参数校验（正是该炸的地方）。

## D-169  `domain/tech.py` 保留 A1 的字段名，只往上加两个字段

**决策**：`CountryTechState` 沿用 A1 已落地的四个字段名（`era` / `unlocked` / `current_focus` / `research_points`），不改成施工文档 B §4.1 里写的 `completed` / `focus`；另补两个字段：`era_entered_turn`（时代驻留计时起点）与 `progress`（逐门已投点数）。文档与代码的名字差异记在附录 B.4。

**理由**：这两组名字只能留一组。A1 的名字已经进了存档（`persistence/snapshots.py` 里的 `country_tech`），改名就得写迁移，而这一改同时落在 A 的文件上（跨界）。文档名字只存在于文档里，改它的代价是一行附录。先保低代价的那一边。
两个新字段不是方便，是必需：时代门槛要比「在本时代待了几回合」，没有起点就无法计算；而 `research_points` 是未投出的点数**池**，它答不了「某一门已投多少」，两个语义挤在一个字段里就会在换方向时静静丢进度。

## D-170  规则包缺值一律降级为「不可用 + 告警」，绝不抛异常

**决策**：科技未定价（`cost: ~`）、时代未填 `min_years`、追赶曲线未填、整份 `tech.yaml` 缺失——四种缺值均产出「本回合无此能力」+ 一条告警码，不抛 `TechRulesError`。呼应者只在**解析**阶段（`parse_tech_rules`）报结构错。呈现层同口径：`cost_points is None` 时写「已投 N（本包未载所需点数）」，不得编一个百分比出来。

**理由**：`tech.yaml` 的数值要到 B5 才填，而时代与科技的管道在 B2 就要跑。若缺值抛异常，那么从 B2 到 B5 之间任何一局都跑不起来，这相当于把调参顺序反锁成了编译依赖。更要紧的是 `RESEARCH_FOCUS` 是 LLM 填的自由文本，它**一定**会出现错 ID；为一句废话终止整个回合是不可接受的。至于百分比：分母未知时给出一个百分比，比不给更坏——模型会拿它当真。

## D-171  一回合至多研成一门，溢出留池而不级联

**决策**：`advance_research` 把「上回溢出 + 本回新点」合成一池投向当前方向；成一门后剩下的点数回到 `research_points` 留到下回合，**不**在同一回合继续结算下一门。时代同理：`next_era` 只看小于且最接近的下一级，一回合至多跃一级。

**理由**：点数不能丢（否则内政的预算请求失去意义），但也不能级联：一笔大投入在一个回合内推平一整排科技，会把「科技逐步推进」这个叙事直接碾掉，而且让时代跃迁变得不可预测。留池同时满足两边：一分不丢，节奇不乱。校准锚点要求「一局至多跃一级且落在中后期」，这一条是它的地基。

## D-172  解锁门由 B 自己幂等注册，不改 `registry_bootstrap.py`

**决策**：`ensure_court_facility_gate()` 在首次跑服役钩子时惰性把 `court_facility_gate` 推进 `_FACILITY_GATES`，按函数身份去重；**不**在 import 时注册。

**理由**：`bootstrap_registries()` 合并了两侧的修正提供器，但解锁门只登了 `WORLD_FACILITY_GATES`——那是 A 的文件，本步禁改。可选方案是开一张跨方请求等 A 动手，但那会把 B2 卡在别人的节奇上；自注册既不跨界也不改行为。不在 import 时做，是因为 `reset_registries()` 在测试里会把注册表清空；import 只发生一次，清空会发生很多次，靠 import 副作用注册的东西在第二个测试里就消失了。

## D-173  时代跃迁与服役告警走模块级缓冲，只留最新一回合

**决策**：`civ_court_hooks` 用 `_ERA_NOTES` / `_UPKEEP_WARNINGS` 两张按局 id 分桶的模块级缓冲，每桶只存 `(turn, 载荷)` 的最新一回合；`era_transition_note()` / `court_upkeep_warnings()` 读，`reset_court_upkeep_log()` 供测试清场。

**理由**：`WorldState` 里根本没有事件容器，而 `turn_orchestrator.py:574` 把服役钩子的返回值直接丢了——那一行在禁改清单上。跃迁发生在服役阶段，而纪要在回合末尾才组装，中间隔着整个服役钩子的返回边界；没有缓冲，这条信息就传不到纪要。只留最新一回合，是为了不让长局里这两张表无限增长（它们不是历史存档，存档是纪要自己）。

## D-174  本步 `unlocks` 全部留空，但解锁门仍然接上

**决策**：`classical/tech.yaml` 里 12 门科技的 `unlocks` 均为 `[]`；`facility_unlocked()` 的判据定为「规则包里没有任何科技声明解锁它 -> 本来就不需要门」。

**理由**：设施的 `modifiers` 要到 A4 才接效果。现在就把设施锁在科技后面，等于在效果还不存在时先把建造管道堵上，而 A 侧的建造测试会因一个与它无关的原因变红。反之，门的代码现在就接，并选了「无人声明则放行」这个默认：等 B5 往 `unlocks` 里填名字时，只改 YAML 就能生效，不需再动引擎。

## D-175  未定价规则包整局只报一条告警，并滤掉每国的「无可研」

**决策**：服役钩子发现 `has_priced_techs()` 为假时，往告警桶的空串键（= 整局告警）写一条 `TECH_RULESET_UNPRICED` 并落一条 `log.info`；同时把各国的 `RESEARCH_FOCUS_NO_CANDIDATE` 过滤掉。

**理由**：未定价时每一国每一回合都会吐一条「无可研」，50 回合 × 数国 = 数百条重复告警，真正的异常会被埋在里面。而它们全部只有一个原因：规则包还没定价。报根因一次，比报症状数百次有用。注意这不是静默失败：根因告警就在那儿，而且它指向可操作的下一步（去填 `cost`）。

## D-176  `render_court_memos_block` 增一个 `civ_tech` 关键字参，且只能嗂君主视图

**决策**：渲染函数新增 `civ_tech: Optional[Any] = None`（缺省时输出逐字节不变）；唤方 `court_decision_service.py` 只从 `session.views[CourtSeat.MONARCH].visible_facts.civ_tech` 取值，视图编译失败时降为 `None`。两处均属§十二 文件清单之外的偏离，故在此登记。

**理由**：时代与学政需要在君主的朝议段出一行，而那一段由这个函数独家组装；不动签名就只能把事实从全局变量里拿，那才是真正难排的耦合。关键字参缺省为 `None` 保证旧唤方与未开文明层的局逐字节不变（已由 `tools/smoke_seat_prompt.py` 实测确认）。
「只能嗂君主视图」是硬约束：各部的事实包已经按席位切过，随手拿一份内政的事实包往君主段上填，会把可见性切分从“数据问题”变回“排版问题”。视图编译失败时宁可少一行，也不得向旁席借事实。

## D-177  `CountryPolicyState` 增 `active` / `changed_turn` 两个字段，以 A1 已交付的代码为准

**决策**：文档 A §4.2 写的 `CountryPolicyState` 带 `active` / `changed_turn`，而 A1 实际交付的是 `axes: dict[str, float]` 与 `last_shift_turn: int`。本步在 A1 字段之上**增补** `active: dict[str, str]`（轴 -> 当前选项）与 `changed_turn: dict[str, int]`（轴 -> 上次改弦回合），原有两个字段不删不改。

**理由**：冷却是**逐轴**的（§7.3），而 `last_shift_turn` 全国只有一个数，回答不了「军务轴上次什么时候改的」；照它实现会让四条轴共用一个冷却，改一条轴就把其余三条冻住十年。删掉 A1 字段是另一种错：那是 A 侧已交付的接口，B 无权删。代码是权威、文档随后修——所以两套并存：`last_shift_turn` 保留为「最近一次任意轴改弦」（纪要与现有测试仍读它），逐轴语义走新字段。

## D-178  改弦调用的网关由三波之后寄存给钩子，不改钩子签名

**决策**：`court_decision_service.decide_courts_for_all_countries` 在三波跑完、`to_result()` 之前，逐国调 `civ_court_hooks.stash_policy_shift_inputs(world=, turn=, country_id=, gateway=, texts_by_seat=)`；`maybe_run_policy_shift(world, ctx)` 自己取回。缓冲与 D-173 同一套「按局按回合、只留最新一回合」。

**收窄**（本步施工中修正）：初稿打算连国家身份一并寄存，实际 `ctx.effective_command` 自带 `country_id` 与 `turn`，故寄存只承担**网关**与**四席奔报正文**两样。寄存越少，「寄存跟 ctx 对不上号」的出错面越小。

**理由**：`maybe_run_policy_shift(world, ctx)` 的签名由文档 A §12 冻结，`turn_orchestrator.py:688` 的唤点在禁改清单上；而 §7.4 要求这一步真的发一次 LLM 调用，钩子手里却没有网关。可选方案是钩子自建网关——那会绕开每国网关分配与并发闸门（`COURT_MIN_PER_COUNTRY_CONCURRENCY`），把成本核算撕成两本账。寄存是唯一既不改签名也不改编排器的路。代价记在这里：这是一次隐式传参，靠命名与注释而不是类型系统担保；寄存缺席时钩子静默不改弦（兼容兵棋模式与只跑世界层的局），而不是报错。

## D-179  「大臣提过这条轴」的判定口径：奔报自由文本里出现轴 ID 或任一选项 ID

**决策**：`axes_mentions` 一族函数（`axis_mentions` / `mentioned_axis_ids`）按席位判定，匹配轴 ID、该轴任一选项 ID，以及调用方可选传入的译名；只扫**自由文本**字段（`stance` / `assessment` / `risk_if_ignored` / `to_monarch` / `revenue_note` / `cut_reason` / `long_term_note` / `reputation_cost`），结构化字段一概不算。子串匹配，大小写不敏感。

**理由**：§7.3 只写「至少一位大臣在 MEMO 里提过这条轴」，没定什么叫提过；不定就等于每个读代码的人各自想一版。选子串而不选语义判定，是因为语义判定要么再发一次 LLM 调用（为省钱而做的门反倒更贵），要么塞一张同义词表（不则每次改词典都要改它）。选自由文本而不选整份奔报，是因为结构化字段（数字、枕举、席位名）里出现轴 ID 是巧合，不是主张。译名走参数而不硬连术语词典，是因为词典要 B5 才落地，硬连会让本步依赖一个还不存在的文件。代价记在这里：模型只用纯译名、而调用方又未传译名时会漏判——漏判的后果只是「今年不改弦」，方向是安全的；反之若宽到无人提也能改，国策就不再源于朝议。

### D-177 补记（B3 第二次字段增补）：`peace_since_turn`

**不开新号的理由**：这是与 D-177 同一类、同口径的第二次 `CountryPolicyState` 增补，不是新决断；另，本步获授的决断号段 D-150…D-179 到 D-179 已用尽，无权自发 D-180（见末尾「待授权」）。

**决策**：`CountryPolicyState` 再增一位 `peace_since_turn: int = 0`（带默认值，旧快照缺键不会反序列化失败）。记法是**反向**的：`note_peace_progress()` 只在**开战的回合**把起点推到当年，无战的回合一个字不改；「和平了多少年」由 `turn - peace_since_turn` 现算。

**理由**：§7.1 的「连续 N 回合未战」是跨回合累计量，而钩子里的缓冲按局按回合、只留最新一回合（D-173），根本存不住它；只有随快照走的状态才存得住。选反向记而不是正向计数器，是因为正向计数一旦漏调一回合就永久偏小且无法自愈，而「起点 + 当前回合」只要开战那一回合没漏就是准的。开战信号取现成的 `world.active_war_enemies(country_id)`，不需动禁改文件，也不需等机制 15 的三类账（B4）。

**本步划界**：只接**和平类**（`peace_years`），判定位置就是 §7.1 明写的 UPKEEP ⑥。战事类（`war_won_outright`）留给 AFTERMATH ② = B4，有测试 `test_war_legacy_is_left_to_the_aftermath_phase` 盯住它在 UPKEEP 不被误颁。未定价（`condition.years` 为 `~`）时一枚不颁，与 §7.6 的冷却同一个下限口径。

**待授权（不自作主张）**：

1. `first_to_tech` 这类「某科技首成」条件在现行 `LegacySpec` 里**无处存放科技 ID**（只有 `condition_type` 与 `condition_years`），因此无法判定。要么给规则包 schema 补一个 `condition.tech` 字段，要么把这枚遗产推到 B5。本步不猜，也不静默乱颁。
2. 决断号段已到头：B4 / B5 需要新的号段。

---

# Commit B4：`relations-ledger`

> D-150…D-179 已在 B3 用尽，本提交不擅造 D-180。毁约链严格执行冻结契约既有的 **D-207**；以下只记实现痕迹。

- PROMISE 方向为承诺国 → 受诺国。`turn > due_turn` 且未兑现时，受诺国反向得到一条 GRUDGE；承诺国只得到一条 `apply_on_turn=turn+1`、`reason_code="BROKEN_PROMISE"`、`source_seat=FOREIGN_MINISTER` 的 `DeferredDomesticEffect`。外交接受度、外交声誉与席位信任均不读不写。
- `entry_id = sha256(pair_key|kind|opened_turn|cause|本回合内序号)`；容器与条目的 `pair_key` 由模型级校验守一致；PROMISE 缺 `due_turn` 直接拒绝。
- GRUDGE / GRATITUDE 按年率与 `turn_span_years` 换算衰减；归档读取时现算；条目永不删除，超阈只告警。
- 财政零历史账字段；军务 / 内政各一个布尔；外务按 `(-weight, entry_id)` 取前 N 条与剩余数；君主每国一行摘要。纪要仍固定五段，历史账变动挂第 4 段、最多两行。
- AFTERMATH ② 由可观察的宣战、已接受应召援战与控制权变化登记恩怨，并接上 B3 留下的战事类遗产；未修改编排器、外交引擎或信任策略。

**B4 目标测试**：`pass=118 fail=0 skip=0`；提示词 smoke 通过，`CIV_HEADROOM=1212`。最终全量基线见交付说明。

**B4 最终回归**：完整 `backend/tests/test_*.py` 按四个互斥分组运行，合计 `pass=1099 fail=0 skip=3`；目标契约 `pass=118 fail=0 skip=0`；`tools/smoke_seat_prompt.py` 通过。

---

# Commit B5：`civ-step2-closeout` 实现记录（不新增 D 号）

> D-150…D-179 已用尽；本关闭件不虚构 D-180。下列内容是冻结契约已有接缝的实现与校准记录，不改变所有权。

- 合流策略：以最终 B4 为朝廷层主体，只选择性带入 A6 的 A 独占世界层实现、规则真源、测试与审计产物；放弃无精确共同祖先的全树三方合并。
- X-A-2：`collect_score_facts(world, turn)` 是 B 侧读取 A 侧计分结果的共享桥。五席只消费事实，不复制 `compute_scores` 公式。
- X-A-3：`collect_projected_food_need(world, country_id)` 是唯一正式共享桥，函数内延迟调用 `population.projected_food_need`；财政和君主均使用同一预计，未知不写成 0。
- `first_to_tech`：全世界只颁一次；首个完成任一科技者获奖；同回合并列按国家 ID 字典序；仍由 `award_legacy()` 保证幂等。
- 正常状态：`RESEARCH_FOCUS_NO_CANDIDATE` 是本时代科技清空后等待驻留门槛；`ERA_TOPPED_OUT` 是顶级时代封顶。保持现有告警码，不在关闭件临时改契约。
- B5 只修改 B 侧定价；时代成本按 A6 实测 `3.0 points/turn` 调平。两个 A6 旧格产出测试仅递进到最终“格为真源”语义，世界层公式未改。
- `backend/app/api/simulations.py` 的 `app.engine.scoring` import 与 B4 输入逐字节一致，不计作 B5 新跨层依赖。
- API 与前端文明字段均为只读投影；旧快照、旧 payload 和无规则包兼容路径继续由回归测试覆盖。
- 最终事实：后端 `1176/0/3`，B5 目标 `132/0/0`，前端可执行集 `84/0`，君主文明局完整实渲染 `4987/6000` token。

# A6.1 — contract-fix

## D-A6.1-01 X-A-3 只在 domain 暴露人口层真源

`domain/civ.py` 的 `collect_projected_food_need(world, country_id)` 只做一次惰性导入并原样返回 `engine.population.projected_food_need()`。domain 不复制人口、口粮、军粮或规则包公式；未知值继续是 `None`，不得伪造成 0。`ScoreFacts` 与 `collect_score_facts()` 保持原样。

## D-A6.1-02 D-209 由发行数据落实一局一朝

三份 A 所有的第二步发行场景把 `MONARCH` 任期从 24 改为 50，等于当前有效 `max_turns`，因此边界值可启动且完整一局不会自然继位。四相仍为 12/14/12/14，严格小于 50，可在局内真实更替。不在 `personnel.py` 或 `turn_orchestrator.py` 增加君主特判。`court_constants_v1()` 与前端预设不属本次发行 YAML 修订，且 `frontend/**` 为禁改边界，故保持输入包原值。

## D-A6.1-03 格状态是文明层产出的唯一真源

文档 A 与 `CellState` 的既有模型注释均明确：人口与产出以 `cell_state` 为真源，`Region` 三字段由 `refresh_region_aggregates()` 回填。A6 规则包开启时，地形表会有意覆盖旧 Region 经济值；`ast_cap` 因此从旧 Region 的 180/90 迁移为格聚合的 140/56。A6.1 修正两条过期 A 测试，不反向改实现，也不把旧 Region 总量压回格。`split_region_values()` 在没有完整地形表的兼容路径仍保留守恒测试。

## D-A6.1-04 B 规则文件测试改为阶段中立契约

规则加载测试不再断言产品包当前必须为空，而是在临时规则包中分别验证：四个 B 文件缺失时合法且返回空段；任一文件存在时必须加载到同名段。测试不要求 A6.1 自带 `tech.yaml`、`policy.yaml`、`ledger.yaml` 或 `lexicon.yaml`，B5 合流也无需修改 A 测试。

# B5 合流契约修订（2026-08-26）

## D-210  validated_memos 是拨付唯一 typed carrier

`ExecutionContext.validated_memos: dict[CourtSeat, CourtMemo]` 保存四臣已经过校验的 typed 奏报；禁止 MONARCH，键必须等于 `memo.seat`。旧 executed-command JSON 缺字段时读为空表。编排器只从本回合 `seat_results` 提取非空 memo，不为称病席伪造默认奏报，不建第二条隐藏通道。

## D-211  一局一朝要求 MONARCH 严格大于 max_turns

人事层先增加 tenure，再以 `tenure >= limit` 更替；君主更替原因是 `SUCCESSION`。所以发行物统一材料化为 `max_turns + 1`，D-209 的终局排除范围包含 MONARCH 的所有更替原因。四臣任期继续严格小于回合上限。

## D-212  工程拨付倍率由 world 规则包定价

`works_grant_factor_adopted = 1.0`，`works_grant_factor_partial = 0.5`。`UNSTATED` 与 `PARTIAL` 同档，`REJECTED` 为 0。军务、外务预算先预留，工程先于科研；`research_share` 不乘裁定倍率。兼容局仍 no-op。

## D-213  typed RESEARCH_FOCUS 在既有 policy hook 落盘

`maybe_run_policy_shift(world, ctx)` 在任何国策早退之前，将 typed 内政奏报的 `research_focus_tech` 写入 `CountryTechState.current_focus`；空串明确清空旧方向。无有效奏报不写。

## D-214  科研金币按每点 10 金消费

科技规则新增 `research_gold_per_point: 10.0`。新增研究点取 `industry × research_share × RESEARCH_RATE`、当回合科研拨款可买点数、建设后实际国库可买点数三者最小值；只有有效方向且实际新增点数时按 `ceil(points × 10)` 扣国库。缺值或非正值产生 `RESEARCH_GOLD_RATE_UNPRICED`，不得退回免费科研；既有溢出池保持原规则。

# B5 冻结契约增补（D-215…D-219，2026-08-26）

## D-215 终局朝愿只落中立结果 DTO

`ReignGoalResult` 只保存 `country_id / goal_id / evaluated_turn / fulfilled / metric / actual / target`。判定只在 `turn >= max_turns` 发生，覆盖 `treasury_at_least`、`peace_years`、`region_controlled`、`allies_at_least` 四种量度；同国、同目标、同判定回合幂等复用。结果写回 `ReignGoal.fulfilled` 与 `WorldState.reign_goal_results`，计分层只读取成功/失败元数据，不改变既有分数算式；纪要固定第 4 段和国家文明页显示同一中立结果。

## D-216 封锁必须由 COMBAT 命令产生并在下一次 UPKEEP 消费

普通敌军驻扎不再自动封锁。有效 `BLOCKADE` 命令在 COMBAT T 写入带 `route_id` 的 `BlockadeMark`，产生 `military.blockade_applied`；无效或过期路线只产生 `military.blockade_no_effect`，不新增 `ValidationCode`。贸易 UPKEEP T+1 只消费精确 T 的同一路线标记，并重新检查战争、路线和邻接正驻军；未续命则下一回合自动开放。

## D-217 文明拨付只认精确 T−1

建设与科研只消费 `allocation.turn == turn - 1`。缺失、陈旧、同回合和未来拨付均按零工程拨款、零科研占比、零国库扣款处理；不得“取最近一份”或延续旧拨付。世界层与朝廷层 50 回合探针均按真实双时间线在 UPKEEP 后写下一回合拨付。

## D-218 每次修正夹取都产生当回合结构化审计事件

`ModifierClampEvent` 使用完整 64 位 SHA-256，身份由 `turn / kind / 规范化 scope_path / raw_value / clamped_value / 有序 source_ids` 决定并去重。八个生产消费点统一走 `resolve_for_world()`；事件只保留当前回合，进入新回合时清空上回合，不设会丢事件的任意条数上限。God 视角看全部，国家视角看世界域与本国域。当前回合审计载荷使 B5 探针快照比为 `1.182705`，故增长护栏从 `<1.10` 调整为 `<1.25`；该护栏防历史累积，不允许静默丢弃本回合夹取。

## D-219 只从接受后的结构化 promise terms 开账

仅 `terms.promise` 可生成承诺；未知/无效结构被规范化剔除，绝不从 `content` 或自由文本做 NLP 推断。PENDING→ACCEPTED 时重新校验 `due_turn >= acceptance turn`，以 `sha256("proposal-promise|proposal_id|recipient")` 为一提议一受诺方的确定性账 ID，发送方为承诺方、接收方为受诺方；规范化履约 JSON 只写 `note`，`summary` 仅展示。AFTERMATH 先机械标记履约，再结算到期承诺：守诺只派生一条 GRATITUDE，违约只派生反向 GRUDGE 与一次 T+1 稳定债。


# 真实运行修复增补（D-220…D-222，2026-08-26）

## D-220 决策副本必须镜像完整文明 UPKEEP

五席状态编译前，决策副本按与权威世界一致的顺序执行：延迟代价、登记 provider、国家科技/国策建账、修正项采集、人口、税收、贸易、建设、旧经济、朝廷 UPKEEP。国家科技/国策初值必须早于修正项采集，保证首回合 ERA/POLICY 即生效。预览朝廷钩子保存并恢复模块级纪要、告警、基线与账目衰减防重复缓冲，只保留深拷贝世界上的状态变化。

## D-221 内政设施菜单与在建占位必须来自同一事实源

`PROPOSED_WORKS` 可选设施必须由当前规则包设施表、科技设施门与 lexicon 联合投影，列出正式 ID、译名、金币、产能和工期。排队/施工单与完工设施共同占用设施位；在建项目显示格键、状态、投入/需求和起始回合。`ruleset_id=""` 的兼容提示词不得新增文明段。

## D-222 商路状态按席位职责投影

财政与外务可见本国参与路线的 ID、伙伴、状态、路径长度和封锁者；财政额外看基准价值，外务不得得到该财政数值。军务不拿整表，只通过合法动作投影获得可封锁目标；内政不拿商路。完整文明局无路线时报告 NONE，兼容局不新增该段。


# 数值压力预设增补（D-223…D-225，2026-08-26）

## D-223 场景可显式携带初始战争与前线

`Scenario.initial_wars` 与 `Scenario.initial_fronts` 是通用、可选且默认空的场景入口。加载时校验战争、前线、国家、地区与部署引用；`WorldState.from_scenario` 深拷贝进入权威容器。旧场景不写这两项时仍从和平空表开局。这样压力预设不用依赖模型先随机宣战，第一回合就能形成战争、补给、贸易和封锁的共同边界。

## D-224 数值压力预设采用四国三十回合

四国是同时保留建设科研国、贸易脆弱国、第三方封锁国和战争防守国的最小规模；30 回合覆盖 4–8 年建设工期、10 年国策冷却、T11/T23 时代窗口与历史账衰减。基础调用量固定为 600，允许少量国策极小调用。预设不是平衡样板，而是有意把人口、粮食、财政、稳定、军费与贸易依赖压成高低梯度的反例生成器。

## D-225 压力预设必须可一键创建且可零 LLM 预检

创建世界页直接列出 `numeric_stress_world`；按钮加载服务端 YAML，预设自身固定 `court_enabled=true`、`ruleset_id=classical` 与 `hex_warfare=true`，不受随机世界参数影响。`scripts/numeric_stress_probe.py` 在联网和付费调用前强制证明：4 国、30 回合、600 基础调用、3 条 OPEN 商路、1 场战争、1 条前线，以及 Calidor 至少两条合法封锁目标。

## D-228 FORTIFY 的可负担性由提示和判官共享

工事成本的唯一公式住 `agents/action_costs.py`。地区/格候选与判官合法值都调用同一函数；当下付不起的目标不是合法动作菜单的一部分。显式提交一个本国未满级但付不起的目标仍返回 `INSUFFICIENT_RESOURCES`，以保留准确诊断。

## D-229 冻结命令的降级只归命令所有者

五席共用一份同国同回合冻结命令，但只有 `MONARCH` 拥有它；旧兼容记录 `seat=None` 视为单领袖所有者。成功大臣不得因君主降级被计作异常。大臣本身的解析错误、验证码或修复仍独立收录。

## D-230 君主用原始完整提示与 10000 总预算

发行方明确否决任何新增提示压缩。`prompt_builder.py` 的提示字符串、合法动作逐行动作排版和御前奏报正文恢复到 D-225；删除 `compacted_sections`、合法动作合并渲染器和奏报缩写器。现有 D-225 记忆/变化/关系裁剪顺序保持，因为“恢复原版”要求不改变原有契约。

君主总硬预算直接设为 10000，并按真正组装发送的单消息核算。首次复验发现，仅提高总墙仍会被旧 `COURT_MEMOS=2200` 分段墙阻断：达到合法字段上限的完整四席奏报为 2267–2413 tokens，120 个君主调用全部会在传输前降级。故 `COURT_MEMOS` 和动态 `LEGAL_ACTIONS` 的分段预算都改为服从 10000 总墙；这只改变接纳阈值，不改变提示正文一字。静态 AST 审计要求 D-225 与 D-230 的提示字符串常量集合完全一致。

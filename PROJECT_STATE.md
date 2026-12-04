# PROJECT_STATE

> 累积记录，每步追加，不重写、不删历史。

项目名：**waragent**
当前基线：v1.46（第一版全部交付）→ v2.0 五席朝廷施工中
本文件最后更新：2026-08-09（运行故障修复）

> 自 Commit 2 起，**施工文档未定义、由实现方自行决断**的条目统一记录在
> [`docs/DECISIONS.md`](docs/DECISIONS.md)，源码内以 `[自行决断 D-xx]` 就地回指。
> 本文件只记录状态与偏差，不重复决断理由。

---

## 1. 已完成步骤列表

| 步骤 | 提交名 | 日期 | 状态 |
|---|---|---|---|
| Step 1 | `court-contracts-and-flag`（施工文档 §15 Commit 1） | 2026-08-06 | 已交付 |
| Step 2 | `court-schema-and-repositories`（施工文档 §15 Commit 2） | 2026-08-06 | 已交付 |
| Step 3 | `minister-memo-pipeline`（施工文档 §15 Commit 3） | 2026-08-06 | 已交付 |
| Step 4 | `three-wave-court-orchestrator`（施工文档 §15 Commit 4） | 2026-08-06 | 已交付 |

### Step 1 范围（只做契约层，不做行为）

本步只落地**数据契约 + 枚举 + 开关 + 场景校验**，不接引擎、不接提示词、不接 API 投影。
所有新模型都是纯 Pydantic 数据结构，没有任何一处被 `turn_orchestrator` 调用。

新建：

- `backend/app/domain/court.py` — §4.1 七个朝廷枚举、§4.2 人格/席位/朝廷状态、§5.5 `CourtRuling`、§4.3 `CourtSeed`
- `backend/app/domain/court_memos.py` — 四臣 `<MEMO>` 机器字段 DTO（字段名以**提示词文档附录 A–D** 为准）、`AdvisoryLimits`
- `backend/app/domain/execution.py` — §8 额度线、§9 官方/实际分离容器、偏移痕迹
- `backend/app/domain/court_minutes.py` — §12 纪要 DTO
- `backend/tests/test_court_models.py` — 本步验收用例（26 条）

修改：

- `backend/app/domain/enums.py` — 新增 `CourtStage`（**未**动 `TurnPhase`，见 §4 待确认 #1）
- `backend/app/domain/constants.py` — 新增六个朝廷常量组 + `CourtConstants`
- `backend/app/domain/events.py` — `AgentCall` 增 5 个朝廷字段，全部可缺省
- `backend/app/domain/commands.py` — `TurnCommandSet` 增 `court_ruling: Optional[CourtRuling] = None`
- `backend/app/domain/world.py` — `WorldState` 增 5 个朝廷字段，全部可缺省
- `backend/app/domain/__init__.py` — 导出新符号
- `backend/app/scenarios/loader.py` — `Scenario` 增 3 字段 + `_validate_court_seeds`
- `scenarios/default_world.yaml` — 显式 `court_enabled: false` + §17.3 阻塞项注释
- `backend/tests/*.py`（27 个）— 场景 fixture 改指根目录唯一真源

---

## 2. 当前契约版本

| 契约 | 版本 / 取值 | 位置 |
|---|---|---|
| 朝廷状态结构版本 | `COURT_SCHEMA_VERSION = 1` | `app/domain/court.py` |
| 旧快照缺 `courts` 时 | `WorldState.court_schema_version` 默认 `0` | `app/domain/world.py` |
| `TurnPhase` | **10 个成员，未改** | `app/domain/enums.py` |
| `ValidationCode` | **16 个，未增未改** | `app/agents/action_validator.py` |
| `TurnCommandSet` | 旧字段全部保留，只加一个可缺省字段 | `app/domain/commands.py` |

### 契约不变量自查（施工文档 §2）

- §2.1 旧 `TurnCommandSet` / 动作接口未推倒 —— 只追加可缺省字段
- §2.2 `commands` 与 `executed_commands` 分离 —— `ExecutionContext` 同时持 `official_command_id` 与 `effective_command`
- §2.3 大臣之言是线不是墙 —— 越线只产 `LineBreach`，**未**接入 `action_validator.validate()`
- §2.5 失败不造假 —— `SeatOutcome.SICK` 已在枚举内，无任何默认值伪造路径
- §2.9 新数值不写死在引擎 —— `CourtConstants` 全部字段**无默认值**，缺值即报错
- §2.10 旧存档可读 —— 所有新字段可缺省，已有回归用例

---

## 3. 当前文件树（已剔除缓存/构建产物）

```
waragent/
├── PROJECT_STATE.md                    ← 本文件
├── READABILITY_LAYOUT_v1.46.md
├── README.md
├── REPORT.md
├── UI_REFRESH_v1.45.md
├── pyproject.toml
├── start.ps1
├── scenarios/
│   └── default_world.yaml              ← 唯一真源（Step 1 加 court_enabled: false）
├── scripts/
│   ├── balance_check.py  ci.sh  fit_default_world_hexes.py
│   ├── gameplay_probe.py  golden_trace.py  prompt_dump.py
│   └── repro_frontend_world.py
├── backend/
│   ├── app/
│   │   ├── config.py  main.py
│   │   ├── agents/     (action_validator, bands, errors, llm_gateway, memories,
│   │   │                narrator, prompt_builder, repair, response_parser,
│   │   │                runtime_config, state_compiler, tokens)
│   │   ├── api/        (_deps, _god_events, _projections, _sse, countries,
│   │   │                diagnostics, events, scenarios, settings, simulations,
│   │   │                stream, system, turns, wars)
│   │   ├── domain/
│   │   │   ├── advisories.py
│   │   │   ├── commands.py          ← 改（+court_ruling）
│   │   │   ├── constants.py         ← 改（+6 组朝廷常量）
│   │   │   ├── court.py             ← 新
│   │   │   ├── court_memos.py       ← 新
│   │   │   ├── court_minutes.py     ← 新
│   │   │   ├── enums.py             ← 改（+CourtStage）
│   │   │   ├── events.py            ← 改（AgentCall +5 字段）
│   │   │   ├── execution.py         ← 新
│   │   │   ├── hexgrid.py
│   │   │   ├── models.py            ← 未改（朝廷模型不散进此处）
│   │   │   └── world.py             ← 改（WorldState +5 字段）
│   │   ├── engine/     (combat, decision_service, diplomacy, economy, elimination,
│   │   │                errors, hexwar, intelligence, memory_bridge, mobilization,
│   │   │                occupation, peace, politics, scoring, turn_orchestrator)
│   │   ├── persistence/(database, repositories, snapshots)
│   │   └── scenarios/  (balance, default_world.yaml, loader ← 改, validator)
│   ├── tests/          (57 个测试模块，含新增 test_court_models.py)
│   ├── tools/          (run_tests.py, stub/pytest.py)
│   └── verify_actions_e2e.py  verify_border.py  verify_v5.py
└── frontend/           (React 19 + TS + Vite，Step 1 未改动)
```

文件总数（剔除 `__pycache__` / `node_modules` / `.git` / `dist` / `.venv`）：**194**

---

## 4. 占位清单（TODO / STUB）

**本步没有任何 mock 冒充真实实现，也没有任何空函数体。**
新增模块全部是数据契约，不含行为逻辑，因此不存在「假装能跑」的占位。

唯一一类需要标注的是**字段清单待确认**的模型：施工文档正文引用了这些模型，但没有逐条给出字段。
源码内已用 `[契约缺口]` 就地标注，字段集取「施工文档散文描述的最小必要项」。

| 模型 | 文件 | 依据 |
|---|---|---|
| `SeatMemoryEntry` | court.py | §6.1 裁剪规则反推 |
| `TrustReadback` | court.py | §10.2 四项最小集 |
| `ReplacementRecord` | court.py | §11.2 / §12.1 |
| `CourtRuling` | court.py | §5.5 |
| `CourtSeed` | court.py | §4.3 |
| `AdvisoryLimits` | court_memos.py | §7 / §8 |
| `MemoSummary` / `CourtRulingSummary` | court_minutes.py | §12.1 五段结构 |
| `LineBreach` / `AdvisoryLineReport` | execution.py | §8.2 |
| `ResourceEnvelope` / `DiplomaticDelivery` | execution.py | §8.3 / §9.3 |
| `DeferredDomesticEffect` | execution.py | §9.3 |
| `CourtConstants` 六组字段名 | constants.py | §16 数值表反推 |

---

## 5. 已知偏差

### 偏差 1：`TurnPhase.INSUBORDINATION` 未加入（**故意**）

施工文档 §3.1 的目标阶段序列含 `INSUBORDINATION`，本步**未**加。原因是加进去会立刻
弄红两处已验收代码，而这两处的修改分属 Commit 4 与 Commit 8：

- `app/engine/turn_orchestrator.py:149` `_PHASE_INDEX = {p.value: i for i, p in enumerate(TurnPhase)}`
- `tests/test_sse_publishing.py::test_all_ten_phases_published_in_canonical_order`
  断言 `idx == list(range(10))`

加入第 11 个成员会把 `DIPLOMACY..SNAPSHOT` 的序号从 4..9 顶到 5..10，SSE 实际发布序号
变成 `[0,1,2,3,5,6,7,8,9,10]` → 直接失败。§14.2 已把「turn.phase_changed：允许
INSUBORDINATION」排给 Commit 8，故本步留白。详见待确认 #1。

### 偏差 2：`backend/app/scenarios/default_world.yaml` 保留为陈旧副本

施工文档要求场景走「唯一真源」。本步把**读取方**（27 个测试模块）全部改指根目录
`scenarios/default_world.yaml`，但**没有删除** backend 副本，因为
`tests/test_hex_upgrade.py::test_root_and_backend_default_world_yaml_hex_centers_match`
（§25.7）正是用来断言两份副本同步的，删掉即弄红。

后果：两份副本在 `military_constants` 上仍有差异（根目录 `0.15/0.4`，backend `0.1/0.3`，
v1.33 调参只落在根目录）。改指根目录后全套测试仍 0 回归。详见待确认 #2。

### 偏差 3：环境缺依赖，§1.2 合并门槛无法在本沙箱达成

本沙箱**无外网**，`pip install fastapi hypothesis` 失败：

```
ERROR: Could not find a version that satisfies the requirement fastapi (from versions: none)
```

因此下列 3 个模块导入失败，且**升级前就已存在**（施工文档 §1.2 记录的基线一致）：

- `tests/test_health.py` → `No module named 'fastapi'`
- `tests/test_hypothesis_smoke.py` → `No module named 'hypothesis'`
- `tests/test_turns_pause_gate.py` → `No module named 'fastapi'`

这 3 条是**环境缺依赖**，不是代码缺陷。在装齐 dev 依赖的 CI 上应自然消失。

---

## 6. 测试基线

| 时点 | 结果 |
|---|---|
| Step 1 之前 | `pass=555 fail=3 skip=0` |
| Step 1 之后 | `pass=581 fail=3 skip=0` |

差值 `+26 pass` 恰好等于 `test_court_models.py` 的 26 条新用例，`fail` 数量与内容完全
未变（仍是上述 3 条环境性导入失败）。**零回归**，包括场景 fixture 改指根目录带来的
`mobilize_ratio 0.1/0.3 → 0.15/0.4` 变化也未弄红任何用例。

---

## 7. 待确认问题（等设计确认，未自行决定）

1. **`TurnPhase.INSUBORDINATION` 何时加** —— 见偏差 1。两种读法：(a) Commit 1 只加枚举、
   同步改 `test_sse_publishing.py` 的 10→11；(b) 留到 Commit 8 与编排一起加。本步选 (b)，
   因为 §14.2 明确把它排给 Commit 8。
2. **backend 场景副本是删是留** —— 见偏差 2。
3. **失效预测状态缺成员** —— §11.2 要求换人后未决预测改为「失效状态」，但 §10.1 的
   `PredictionStatus` 只有 `PENDING/HIT/MISS/INDETERMINATE`。契约不得擅改，故未加成员。
4. **§4 表格未给字段清单的模型** —— 见占位清单第 4 节，共 11 个。
5. **`CourtConstants` 数值全缺** —— §16 只给了字段语义没给数值。全部设为必填无默认，
   这正是默认世界必须保持 `court_enabled: false` 的直接原因。
6. **君主人格镜像校验为推导** —— 「MONARCH ⇒ 必须有 `monarch_persona`；非君主 ⇒ 必须为
   `None`」是由 §4.3「与在任君主的 `monarch_persona` 校验」反推的，文档未明写。
7. **六个新枚举不在 §4.1 契约表内** —— `DeficitVerdict` / `FactionAttitude` /
   `LimitSource` / `DeliveryTone` / `LineStatus` / `AdvisoryLine`，取自提示词文档附录
   A–D 的机器字段取值域与 §5.4/§8.2/§9.3 正文。需要确认是否升格为正式契约。
8. **备忘录字符上限只导出未强制** —— `STANCE_MAX_CHARS` 等 8 个常量已按提示词文档定义，
   但**未**在 DTO 上强制截断，截断属 Commit 3 的 `memo_validator` 职责。
9. **新旧结构版本号并存** —— 新建朝廷 `COURT_SCHEMA_VERSION = 1`，旧快照
   `WorldState.court_schema_version` 默认 `0`（§13.4）。
10. **`MemoSummary` 无独立 `repair_used` 字段** —— 复用 `outcome: SeatOutcome` 的
    `REPAIRED` 承载，避免同一事实两处存。
11. **`max_structural_repairs_per_seat` 被校验锁死为 1** —— 依 §5.3/§12.2「每席至多一次
    结构修复」，写成校验而非默认值，防止场景把它调大。

---

## 8. 痕迹提醒（附录有、施工文档未包含，本步未实现）

- 附录 v2.0 提到的朝廷派系政治联动、大臣之间的私下串联，施工文档 §15 的十个 Commit
  中均无对应条目，本步未实现，仅记录。
- 附录提到的君主更替引发的全席信任重置曲线，施工文档只给了
  `CourtPersonnelConstants.trust_on_replacement` 单值，未给曲线，本步按单值建模。

---
---

# Step 2 —— `court-schema-and-repositories`（施工文档 §15 Commit 2）

> 以下为 Step 2 追加内容。Step 1 的记录全部保留在上方，未修改。

## 2.1 本步范围

只做**持久化层**：迁移、表与列、Repo、旧快照回填。
**仍未**接引擎、未接提示词、未接 API；`turn_orchestrator` 一行未动。
新 Repo 目前除测试外无调用方，这是按 §15 拆分的预期状态。

### 新建

- `docs/DECISIONS.md` —— 自行决断登记册（C-01…C-06、D-01…D-16）
- `backend/tests/test_court_migration.py` —— 就地升级 + 幂等 + 旧快照验收（14 条）

### 修改

- `backend/app/persistence/database.py` —— `schema_migrations` 表、迁移注册表、
  `_migrate_0002_court_step1`、`applied_migrations()` / `newly_applied_migrations()`
- `backend/app/persistence/repositories.py` —— `_seat_rank_sql`、`AgentCallRepo` 三列与
  `list_by_turn`、新增 `ExecutedCommandRepo` 与 `CourtMinuteRepo`
- `backend/app/persistence/snapshots.py` —— `SnapshotFormatError`、`is_legacy_snapshot`、
  旧快照内存回填
- `backend/app/persistence/__init__.py` —— 导出新 Repo 与新快照助手
- `backend/app/domain/court_minutes.py` —— `advisory_limits` → `advisory_lines`（D-01）
- `backend/app/domain/court.py` —— `PredictionStatus` 新增 `VOIDED`（D-06）
- `backend/tests/test_persistence.py` —— 新增 14 条 Repo 用例
- `backend/tests/test_court_models.py` —— 枚举契约断言同步 D-06

---

## 2.2 契约版本（Step 2 后）

| 契约 | 版本 / 取值 | 位置 |
|---|---|---|
| SQLite 迁移版本 | `0001_baseline` → `0002_court_step1` | `schema_migrations` 表 |
| 朝廷状态结构版本 | `COURT_SCHEMA_VERSION = 1`（未变） | `app/domain/court.py` |
| `PredictionStatus` | **4 → 5 个成员**（+`VOIDED`，D-06） | `app/domain/court.py` |
| `CourtMinute` 字段名 | `advisory_lines`（D-01 对齐 §12.1） | `app/domain/court_minutes.py` |
| `TurnPhase` | **10 个成员，仍未改** | `app/domain/enums.py` |
| `ValidationCode` | **16 个，仍未增未改** | `app/agents/action_validator.py` |
| `commands` 表 | **DDL 与 payload 格式一字未动** | `persistence/database.py` |

### 新增 schema（均由 `0002_court_step1` 引入，不在基线 DDL 里，D-09）

| 对象 | 内容 |
|---|---|
| 表 `schema_migrations` | `version TEXT PK` / `applied_at TEXT NOT NULL`（属基线 DDL） |
| 表 `executed_commands` | 主键 `sim:turn:country`（D-10），`payload_json` 存完整 `ExecutionContext`（D-04） |
| 表 `court_minutes` | `UNIQUE(simulation_id, turn, country_id)`，`payload_json` 存完整 `CourtMinute`（D-08） |
| 列 `agent_calls.seat` / `.wave` / `.court_session_id` | 均可为 NULL，旧单领袖行写 NULL |
| 索引 ×4 | `ix_agent_calls_sim_turn_country_seat`、`ix_agent_calls_sim_turn_session`（§13.2 要求）；`ix_executed_commands_sim_turn`、`ix_court_minutes_sim_turn`（D-07 追加） |

### 契约不变量自查（§2）

- §2.2 `commands` / `executed_commands` 分离 —— 两张独立表，
  `test_official_and_executed_commands_live_in_separate_tables` 断言官方 payload 字节级不变
- §2.6 降级留痕 —— `seat` 为 NULL 即「旧单领袖记录」，不伪造默认席位
- §2.8 确定性 —— `list_by_turn` 四级确定排序（D-05），未使用内置 `hash()`
- §2.10 旧存档可读 —— v1.46 库就地升级 + 旧快照内存回填，均有用例

---

## 2.3 当前文件树变更（相对 Step 1）

```
waragent/
├── docs/                                ← 新建
│   └── DECISIONS.md                     ← 新：自行决断登记册
└── backend/
    ├── app/
    │   ├── domain/
    │   │   ├── court.py                 ← 改（+PredictionStatus.VOIDED）
    │   │   └── court_minutes.py         ← 改（advisory_lines）
    │   └── persistence/
    │       ├── __init__.py              ← 改（导出新 Repo）
    │       ├── database.py              ← 改（迁移框架 + 0002）
    │       ├── repositories.py          ← 改（+2 Repo，+list_by_turn）
    │       └── snapshots.py             ← 改（旧快照回填 + 错误类型）
    └── tests/
        ├── test_court_migration.py      ← 新（14 条）
        ├── test_court_models.py         ← 改（枚举断言 +VOIDED）
        └── test_persistence.py          ← 改（+14 条）
```

测试模块总数：**58**（Step 1 为 57）。

---

## 2.4 占位清单（TODO / STUB）

**本步仍然没有任何 mock 冒充真实实现，没有空函数体，没有静默 `except: pass`。**
两个新 Repo 都是真实的 SQL 读写，不是内存假实现。

唯一待补的是**调用方缺席**（属后续 Commit 的范围，不是占位）：

| 符号 | 目前调用方 | 预期接入点 |
|---|---|---|
| `ExecutedCommandRepo` | 仅测试 | Commit 6（实际命令） |
| `CourtMinuteRepo` | 仅测试 | Commit 8（纪要组装与 API） |
| `AgentCallRepo.list_by_turn` | 仅测试 | Commit 4（三波编排） |
| `CourtMinuteRepo.list_for_country` | 仅测试 | Commit 7（信任回读） |
| `is_legacy_snapshot` | 仅测试 | Commit 10（回滚与存档升级提示） |

---

## 2.5 Step 2 已知偏差

### 偏差 4：修改了两处 Commit 1 已验收的契约

两处都是**向施工文档对齐**，不是偏离它，但仍作为偏差显式登记：

| 位置 | 变更 | 依据 |
|---|---|---|
| `CourtMinute.advisory_limits` | → `advisory_lines` | §12.1 推荐 DTO 逐字写的就是 `advisory_lines`（D-01） |
| `PredictionStatus` | +`VOIDED` | §11.2 要求的「失效状态」在 §4.1 枚举里无对应成员（D-06） |

`PredictionStatus` 的变更弄红了 `test_court_enums_match_contract`，已同步修正。
这是本步唯一一次真实回归，已修复并在 `docs/DECISIONS.md` D-06 记录连带修改。

### 偏差 5：旧快照回填只在内存，不回写磁盘

`load_world` 对缺朝廷字段的旧快照在**内存**补 `{}` / `[]` / `0`，不修改已存储的 JSON。
后果：同一条历史快照每次读取都要回填一次（开销可忽略）。
收益：历史快照保持字节级可审计，回滚到 v1.46 时旧引擎仍能原样读。详见 D-14。

### 偏差 6：两个新 Repo 尚无生产调用方

见 2.4。这是 §15 拆分的直接后果，不是遗漏。

### 偏差 1 / 2 / 3（Step 1 登记）状态

- 偏差 1（`TurnPhase.INSUBORDINATION` 未加）—— **仍然成立**。§14.2 已明确排给 Commit 8，
  属于「已定义」而非「未定义」，不适用自行决断授权。
- 偏差 2（backend 场景副本）—— **仍然成立**，本步未触及。
- 偏差 3（环境缺 fastapi / hypothesis）—— **仍然成立**，3 条失败内容与 Step 1 逐字相同。

---

## 2.6 测试基线

| 时点 | 结果 |
|---|---|
| Step 1 之前 | `pass=555 fail=3 skip=0` |
| Step 1 之后 | `pass=581 fail=3 skip=0` |
| Step 2 之后 | `pass=609 fail=3 skip=0` |

差值 `+28 pass` 恰好等于新增用例数（`test_court_migration.py` 14 条 +
`test_persistence.py` 14 条）。`fail` 数量与内容完全未变，**零回归**。

### 本步直接针对 DoD 的用例

| DoD | 用例 |
|---|---|
| 在已有 v1.46 SQLite 上原地升级 | `test_upgrade_in_place_from_v146_database`、`test_existing_v146_rows_survive_the_upgrade` |
| 重复启动迁移无副作用 | `test_repeated_startup_has_no_side_effects`（连启 4 次） |
| 事务回滚 | `test_transaction_rollback_leaves_no_court_rows`（§16.2-8）、`test_failed_migration_rolls_back_the_whole_batch` |
| 旧快照回填 | `test_legacy_snapshot_loads_with_court_fields_backfilled` 等 6 条 |

---

## 2.7 本步新增的自行决断

完整理由见 [`docs/DECISIONS.md`](docs/DECISIONS.md)。此处只列索引：

D-01 `advisory_lines` 对齐 · D-02 迁移代码位置 · D-03 版本号与基线追记 ·
D-04 `executed_commands` payload 粒度 · D-05 确定性排序 · D-06 `VOIDED` ·
D-07 索引命名 · D-08 `court_minutes` payload 粒度 · D-09 基线 DDL 冻结 ·
D-10 行 ID 确定性 · D-11 schema 相等断言方式 · D-12 `INSERT OR REPLACE` ·
D-13 `SnapshotFormatError` · D-14 回填默认表边界 · D-15 v1.46 夹具派生式 ·
D-16 新 Repo 方法集

同时把 Commit 1 的 6 项旧「待确认问题」追认为正式决断 C-01 … C-06。

---

## 2.8 痕迹提醒（附录有、施工文档未包含，本步未实现）

- 附录提到的「朝议历史全文检索 / 跨局档案」，施工文档 §13 只要求按
  `(simulation_id, turn, country_id)` 可查，本步只做到这个粒度，未做全文索引。
- 附录提到的「朝廷快照独立于世界快照存储」，§13.4 明确把 `courts` 放在
  `WorldState` 内随世界快照一起序列化，本步以施工文档为准。

---
---

# Step 3

提交名：`minister-memo-pipeline`（施工文档 §15 Commit 3）。日期：2026-08-06。状态：已交付。

## 3.1 本步范围

本步落地**大臣奏报的完整入口链路**：从一块原始文本到一份强类型奏报 DTO，
以及一份按席位删减过的事实包。

**本步不做**：三波编排（Commit 4）、君主诏令归一（Commit 5）、额度线入引擎
（Commit 6）、信任回读（Commit 7）、纪要 API（Commit 8）。
四个新模块到目前为止**没有任何一处被 `turn_orchestrator` 调用**，
`court_enabled` 仍为 `false`，旧链路零影响。

## 3.2 当前契约版本

| 契约 | 版本 | 本步是否变动 |
|---|---|---|
| `COURT_SCHEMA_VERSION` | 1 | 否 |
| 迁移链 | `0001_baseline` → `0002_court_step1` | 否 |
| 旧 `ValidationCode`（16 个） | 不增不改 | 否 |
| `MEMO_CONTRACT_VERSION` | **1（本步新立）** | 新增 |

`MEMO_CONTRACT_VERSION` 是奏报字段集的版本号，与 `COURT_SCHEMA_VERSION`（存档结构）
独立演进。`CourtViewPackage.output_contract_version` 直接转发它。

## 3.3 文件树变更

新建（四个源文件 + 三个测试文件）：

| 文件 | 行数 | 职责 |
|---|---|---|
| `backend/app/agents/memo_parser.py` | 369 | §5.1 `<MEMO>` 块提取与字面归一，不做语义判断 |
| `backend/app/agents/memo_validator.py` | 1119 | §5.2 四席分型、夹回与警告、`build_advisory_limits` |
| `backend/app/agents/minister_repair.py` | 327 | §5.3 一次定向修复与称病降级 |
| `backend/app/agents/court_state_compiler.py` | 941 | §6.1/§6.2 全量事实 → 五个白名单视图 |
| `backend/tests/test_memo_parser.py` | 22 条 | 块提取、归一、字段顺序、未知字段丢弃 |
| `backend/tests/test_memo_repair.py` | 13 条 | 修复预算、四条降级路径、提示词不泄漏 |
| `backend/tests/test_court_state_compiler.py` | 30 条 | 五个字段集逐字锁死、记忆裁剪、适配器 |

修改：

- `backend/app/agents/state_compiler.py` — 973 → **1174** 行。末尾追加 §6.1 公开包装层
  （15 个函数，D-27）。**旧代码一行未改**，已有行为零变化。
- `docs/DECISIONS.md` — 243 → **360** 行，新增 D-17 … D-32 与三条痕迹提醒。
- `PROJECT_STATE.md` — 本文件。

导入方向硬规则（§2.7）：

```
court_state_compiler → memo_validator → memo_parser → domain
         ↓                                            ↑
   state_compiler ─────────────────────────────┘
```

`memo_validator` **不**反向依赖 `court_state_compiler`；两者之间的适配器
`memo_context_for()` 住在下游。

## 3.4 占位清单（TODO / STUB）

**本步新增代码零占位。** 四个模块内没有任何 `TODO` / `STUB` / 空实现；
所有函数都有真实行为与测试。

全局占位清单（累计，来自 Step 1/2，本步未新增也未消除）：

1. `court_enabled` 默认为 `false`，默认场景未提供五席种子（§17.3 阻塞项）。
2. `CourtConstants` 部分数值仍为占位默认值，待设计确认。

## 3.5 已知偏差

| 编号 | 偏差 | 归属 |
|---|---|---|
| ① | 大臣调用的 `transport_retries=0` 未落地（§5.3 第 5 条）。本步只保证分型层最多修一次。 | D-30，Commit 4 |
| ② | `InteriorMemo.mobilization_stability_cost` 在 DTO 上不可空，未知时存 `0.0` 并靠警告串桥接到线层的 `UNKNOWN`。 | D-31，有意保留 |
| ③ | 本地无网络，`fastapi` / `hypothesis` 不可安装，3 条导入失败恒存。§1.2 的 0-fail 合入门槛只能在 CI 验证。 | 环境 |

## 3.6 测试基线

| 阶段 | pass | fail | skip |
|---|---|---|---|
| Step 1 前 | 555 | 3 | 0 |
| Step 1 后 | 581 | 3 | 0 |
| Step 2 后 | 609 | 3 | 0 |
| **Step 3 后** | **674** | **3** | **0** |

新增 65 条全绿；3 条 fail 是 §3.5 ③ 的环境固有项，与本步无关。
运行：`cd backend && python3 tools/run_tests.py`（运行器忽略单文件参数，必须跑全量）。

### DoD 映射（§16.3 / §18）

| 验收项 | 落地位置 |
|---|---|
| 缺块 / 必填行缺失 → SICK，不造假奏报 | `test_memo_repair.py::test_no_block_without_gateway_is_sick` |
| 最多一次定向修复 | `::test_repair_still_bad_is_sick_and_only_tried_once` |
| 修复提示不得搬运提示词正文 | `::test_repair_prompt_has_field_names_but_no_prompt_body` |
| 数字超区间 → 夹回 + 警告，不重试 | `::test_clamped_value_does_not_trigger_repair` |
| 大臣之言是线不是墙 | `test_memo_parser.py` 未知字段丢弃 + `ILLEGAL_ACTION` 路径 |
| 按席位信息边界（财政看不到战线） | `test_court_state_compiler.py` 五个 `*_whitelist_is_exact` |
| 第二波席位必须先有额度线 | `::test_second_wave_seats_require_advisory_limits` |
| 旧链路零回归 | 全量 609 条旧用例仍全绿 |

## 3.7 自行决断索引

本步新增 **D-17 … D-32**，全文在 [`docs/DECISIONS.md`](docs/DECISIONS.md)。一行摘要：

| 编号 | 一句话 |
|---|---|
| D-17 | 不建动作名别名表，不猜 |
| D-18 | 必填集取最小（4/4/2/4 行） |
| D-19 | 新建四值 `MemoIssue`，不动旧 16 个 `ValidationCode` |
| D-19b | 未知目标置空 + 警告，不判失败 |
| D-20 | `BUDGET_REQUEST` 部分可解析则缺的夹 0 |
| D-21 | 外交 `content` 上限 200 字 |
| D-22 | `SICK` 映射为 `AgentCallStatus.DEGRADED` |
| D-22b | 夹回警告不触发修复 |
| D-23 | `SeatResult` 形状锁定 |
| D-24 | 白名单用五个独立类型，不用 dict 过滤 |
| D-25 | 财政/内政 `legal_actions=None` |
| D-26 | 记忆上限 6 条 / 600 字 / 10 回合 |
| D-27 | §6.1 助手为薄层包装，零行为变化 |
| D-27b | `trust_band` 未知时为空串，不伪造 0.5 |
| D-28 | 外务战线趋势由战局档直接映射 |
| D-29 | `build_advisory_limits` 住在 `memo_validator` |
| D-30 | 大臣调用 `transport_retries=0` 延后到 Commit 4 |
| D-31 | `stability_cost` 未知的 DTO↔线桥接 |
| D-32 | `memo_context_for` 用 `isinstance` 反推存量 |

## 3.8 痕迹提醒（附录有、施工文档未包含，本步未实现）

1. **民食需求量公式缺失。** 两份文档都没给人口→口粮的换算，本步只暴露
   `population_total` 与 `food_stock` 两个原值，不发明系数。
2. **战争花费与得分事实未入表。** 原计划的 `WarCostFacts` / `ScoreFacts` 已删：
   战争花费公式文档未给，`engine/scoring.py` 又在模块边界之外。
3. **`compile_decision_package` 内联仪表盘未抽取。** 会动到 609 条旧测试基线，
   收益不抵风险；D-27 的薄层包装已足够支撑 Commit 3、4。

---

## 4. Step 4 范围（`three-wave-court-orchestrator`）

本步只做**调度与隔离**：把 Commit 3 已经能单独跑通的大臣奏报管线，按 §3.3 的
三波屏障编排起来，并把并发限流从「每个网关各管各的」收拢为进程级协调器。
**不**做君主裁断归一器、**不**做额度线执行、**不**做信任回读与人事、**不**动前端。

### 4.1 新建

- `backend/app/engine/court_decision_service.py`（1148 行） — §7.1 五个入口：
  `compile_court_session` / `run_limit_wave` / `run_request_wave` / `run_monarch_wave` /
  `decide_courts_for_all_countries`；另含 `CourtWaveScheduler`、`WaveTiming`、`SeatTiming`、
  `CourtSession`、`CourtSessionResult`、`estimate_court_call_budget`。`__all__` 26 项。
- `backend/tests/test_court_wave_scheduler.py`（11 条） — §15 Commit 4 DoD 的那份证明。
- `backend/tests/test_court_decision_service.py`（17 条） — 无网关路径、屏障、故障隔离、预算。

### 4.2 修改

- `backend/app/agents/llm_gateway.py` — 新增 `LlmConcurrencyCoordinator`（进程级 global
  信号量 + 每国 country 信号量，模型不同也共享 global）、`LLM_ROLE_MINISTER`、
  `COURT_MIN_PER_COUNTRY_CONCURRENCY = 2`；`call()` 增可选 `seat` / `timeout_seconds` /
  `transport_retries`。旧的 `global_concurrency=` / `per_country_concurrency=` 构造参数保留。
- `backend/app/agents/runtime_config.py` — `LlmRuntimeConfig.court_mode`；
  `validate_court_concurrency()`（落盘前校验）；`get_coordinator()` 按容量元组缓存；
  `build_gateway()` 改传共享协调器。
- `backend/app/config.py` — 新增 `llm_court_mode`（默认 `False`）。旧默认值未动。
- `backend/app/api/settings.py` — `LlmSettingsPatch.court_mode`；并发下限违规返回 **422** + 原文。
- `backend/app/engine/turn_orchestrator.py` — `estimate_call_budget()` 按 §7.3 加键（旧七键
  原样保留）；`_advance_locked` 的 Phase B 增加 `world.court_enabled` 分支，为真时路由到
  `decide_courts_for_all_countries`，为假时走原路径。

### 4.3 契约版本

未变。`COURT_SCHEMA_VERSION = 1`、`MEMO_CONTRACT_VERSION = 1`，旧 16 个 `ValidationCode`
不增不改，旧命令接口未动。本步未新增任何枚举成员，因此不构成契约变更。

### 4.4 占位清单（STUB / TODO）

| 位置 | 性质 | 何时替换 |
|---|---|---|
| `court_decision_service.render_seat_prompt_stub()` | **显式 STUB**：只渲染机器字段与本席可见事实，不含人格/执念/训诫正文 | 正式席位渲染器接入时（提示词正文住在《五席提示词全文》） |

除此之外本步无其他占位。上游各步的占位清单见各自章节。

### 4.5 已知偏差

1. **君主波复用旧管线，`ruling` 恒为 `None`。** 本步第三波调用
   `decision_service.decide_for_country()` 产出官方命令，并给它的 `AgentCall` 补上
   `seat=MONARCH` / `wave=RULING` / `court_session_id`。奏报注入与 `CourtRuling` 归一
   属 §5.5，排在 Commit 5。
2. **§3.2 的 UPKEEP 前置顺序未修。** §1.1 的缺陷（决策读到 UPKEEP 之前的快照）
   需重排三段事务边界，会动到 SSE 阶段序与幂等重放，影响面超出本步，原样留存。
3. **`world.court_enabled` 默认仍为 `false`。** §17.3 的放量阻塞项未解（五席在任者/人格/
   候补池未确认、`CourtConstants` 有缺值、前端未改造）。新路径只能由显式开关进入，
   默认一局的行为与 Step 3 逐字相同。
4. **大臣提示词为 STUB。** 见 4.4。因此现阶段即使接上真网关，四臣产出的奏报质量
   也不代表成品水平。

### 4.6 测试基线

Step 3 后 `pass=674 fail=3` → Step 4 后 **`pass=702 fail=3 skip=0`**，新增 28 条全绿，
无旧用例回退。三条 fail 仍为沙箱无网络导致的 `fastapi` / `hypothesis` 导入失败，
与本步无关。命令：`cd backend && python3 tools/run_tests.py`。

DoD 两条硬断言已在 `test_court_wave_scheduler.py` 与 `test_court_decision_service.py` 落实：

- 同波两席真并行——用 `threading.Barrier` 硬碰（串行则屏障超时碰碎），并断言
  `WaveTiming.max_overlap() >= 2`。
- 第二波 `earliest_start >= ` 第一波 `latest_finish`，第三波同理（端到端跑一次验证）。

### 4.7 本步自行决断（详见 `docs/DECISIONS.md`）

| 编号 | 一句话 |
|---|---|
| D-33 | 协调器住 `llm_gateway.py`，按容量元组缓存 |
| D-34 | 全局 `court_mode` 开关承担并发下限校验 |
| D-35 | `seat` 只进日志，不进并发键 |
| D-36 | `transport_retries` 按次覆盖（D-30 关闭） |
| D-37 | 单共享线程池，禁嵌套并发 |
| D-38 | 会话 ID 用 sha256，不用内置 `hash()` |
| D-39 | 会话可变、结果冻结，冻结时校五席 |
| D-40 | 提示词协议注入 + 显式 STUB |
| D-41 | 大臣 `temperature=0.6` / `max_tokens=700` |
| D-42 | 每国网络调用上限 10 = 8 + 2 |
| D-43 | 预算加键不改键 |
| D-44 | `ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL = 1200`，仅展示 |
| D-45 | 席位异常 → `SEAT_ORCHESTRATION_ERROR` 称病 |
| D-46 | `timings_out` 出参供 DoD 断言 |
| D-47 | 出局国家不参加朝议，预算也用活跃数 |

### 4.8 痕迹提醒（附录有、施工文档未要求本步实现）

4. **君主提示词尚未注入四份奏报与两条咨询线。** 归 Commit 5。
5. **§3.2 的 UPKEEP 顺序缺陷本步未修。** 见 4.5 第 2 条。

### 4.9 编码卫生（本步顺手清理）

打包前全树扫了一遍 U+FFFD 替换字符（历史编码损伤遗留的坏字），**后端已清零**：

| 文件 | 位置 | 性质 |
|---|---|---|
| `engine/court_decision_service.py` | 2 处注释/文档字符串 | 本步新写，已修 |
| `agents/llm_gateway.py` | 1 处注释 | 已修 |
| `agents/runtime_config.py` | 1 处注释 | 已修 |
| `agents/state_compiler.py` | 1 处注释 | 已修 |
| `agents/prompt_builder.py` | 1 处**人格提示词正文** | 已修（会真实进入模型输入，属质量缺陷而非注释） |
| `tests/test_court_migration.py` | 1 处注释 | 已修 |

修复只换坏字，不改句意、不动逻辑，修后全套用例仍为 `pass=702 fail=3`。

**未清（列为痕迹提醒）**：`frontend/src/api/client.ts`、
`frontend/src/features/map/WorldMap.tsx`、`frontend/src/App.tsx` 三个文件共 12 个坏字，
其中 `App.tsx:198` 那一处是**用户可见的 toast 文案**。前端属 Commit 9 `court-ui` 的
模块边界，本步不越界改动，留给那一步一并处理。

## 5. Step 5 范围（`monarch-ruling-compatibility`）

本步只做一件事：把君主 `<DECISION>` 末尾多出的三行裁断元数据
（`ADOPTED_FROM` / `REJECTED` / `RULING_REASON`）读进来、归一成 `CourtRuling`、
挂到官方命令上，**同时保证这三行整个写坏也不影响旧命令的执行**。

### 5.1 新建

| 文件 | 行数 | 职责 |
|---|---|---|
| `backend/app/agents/court_ruling_normalizer.py` | 283 | 席位去重、同席冲突降级、缺席补 `UNSTATED`、理由截断（只截纪要副本） |
| `backend/tests/test_court_ruling_normalizer.py` | 138 | 归一器 15 条用例 |

### 5.2 修改

| 文件 | 行数变化 | 说明 |
|---|---|---|
| `backend/app/agents/response_parser.py` | 271 → 350 | `_FIELD_KEYS` 增三键并导出 `RULING_FIELD_KEYS`；`ParsedDecision` 增四字段；ASCII/中文席位别名表与 `_parse_seat_list()` |
| `backend/app/agents/repair.py` | 278 → 370 | `_ruling_source` / `_ruling_preservation_clause` / `_attach_ruling`，五个出口统一收口 |
| `backend/app/domain/commands.py` | 130 → 142 | `with_court_ruling()` / `adopted_seats` / `rejected_seats` 三个只读访问器 |
| `backend/app/engine/court_decision_service.py` | 1148 → 1153 | 君主波把 `command.court_ruling` 转存进 `session.ruling`；两处过期文档字符串改写 |
| `backend/tests/test_response_parser.py` | 104 → 163 | 新增 5 条 |
| `backend/tests/test_repair.py` | 159 → 232 | 新增 5 条 |

### 5.3 契约版本

`COURT_SCHEMA_VERSION` 不变。**本步没有改动任何契约**：

- 旧 16 个 `ValidationCode` 不增不改（§2 不变量 / §8.1）。
- `RulingDisposition` 三个成员不增不改（`tests/test_court_models.py:85` 有穷举断言）。
- `CourtRuling` 与 `TurnCommandSet.court_ruling` 的字段形状沿用 Commit 1，
  本步只加**只读访问器**和一个 `model_copy` 包装，不动字段。
- `AgentCall.parsed_payload` 沿用既有 `dict[str, Any]`，只是首次被君主席位使用。

### 5.4 占位清单（STUB / TODO）

本步**没有新增占位**。Commit 4 登记的 `render_seat_prompt_stub()` 仍在，状态不变。

### 5.5 已知偏差

**偏差 7：理由的纪要副本目前无人消费。**
§5.5 要求「理由超长只截断纪要副本，不改官方原始响应」。本步实现了 `summary_reason()`
与 `TRUNCATED:RULING_REASON:<n>-><limit>` 警告，但组装 `CourtMinute` 在 Commit 8，
所以截断副本眼下只有测试在调用。`CourtRuling.reason` 保存的**始终是官方原文**。

**偏差 8：`session.ruling` 写了但还没有读者。**
君主波已把裁断转存进会话，`CourtSessionResult.ruling` 因此不再恒为 `None`；
真正读它的 `court-state` 接口与纪要在 Commit 8。本步只负责把值算对、存对。

### 5.6 测试基线

| 阶段 | 结果 |
|---|---|
| Step 3 结束 | `pass=674 fail=3` |
| Step 4 结束 | `pass=702 fail=3` |
| **Step 5 结束** | **`pass=727 fail=3 skip=0`** |

新增 25 条全绿，无旧用例回退。3 条 fail 仍是沙盒无网络导致的 `fastapi` /
`hypothesis` 导入失败，与本步无关。

DoD 映射（§15 Commit 5）：

| DoD 条款 | 对应用例 |
|---|---|
| 附加字段全部损坏时，合法旧 `DECISION` 仍 `COMPLETED` | `test_broken_ruling_rows_do_not_break_a_legal_old_decision` |
| 非法旧动作仍按原码修复 / 降级 | `test_illegal_old_action_still_degrades_and_keeps_ruling` |
| 三行不得污染旧字段 | `test_ruling_rows_do_not_leak_into_public_message`、`test_garbage_ruling_rows_keep_old_fields_intact` |
| 旧块完全不受影响 | `test_legacy_block_leaves_court_ruling_none`、`test_legacy_block_has_no_ruling_fields` |

### 5.7 本步自行决断（详见 `docs/DECISIONS.md` D-48…D-58）

| 编号 | 决断 |
|---|---|
| D-48 | 裁断走旁路，收口在 `finalize_country_decision` 的五个出口 |
| D-49 | 警告沿用 `TOKEN:字段:值` 词表，发射顺序固定 |
| D-50 | `RULING_REASON_MAX_CHARS = 120` 放归一器，不进 `CourtConstants` |
| D-51 | HOLD / 降级路径也附裁断，补 `HOLD_DOWNGRADED` |
| D-52 | 修复轮丢了三行则回退用首轮解析 |
| D-53 | 第 5 条修复要求条件式追加，`build_repair_prompt()` 不动 |
| D-54 | 裁断写进 `agent_call.parsed_payload` |
| D-55 | `TurnCommandSet` 加三个只读访问器 |
| D-56 | ASCII 与中文席位别名分表，分隔符扩到 `，、;；/` |
| D-57 | 君主波把裁断转存到 `session.ruling` |
| D-58 | 修掉三行泄漏到 `PUBLIC_MESSAGE` 的潜在缺陷 |

### 5.8 痕迹提醒（附录有、施工文档未要求本步实现）

6. **阳奉阴违检测不在本步。** 判定所需的 `dispositions` 已产出可用，检测逻辑、
   `TurnPhase.INSUBORDINATION` 与 `engine/insubordination.py` 属 Commit 8。
7. **理由的纪要副本暂无消费方。** 渲染进 `CourtMinute` 是 Commit 8 的事。

痕迹提醒 4（君主提示词未注入奏报与两条线）本步**部分兑现**：解析与归一已完成，
剩余的「把四份奏报摘要与两条咨询线喂进君主视野」属 §6，顺延至 Commit 6。

### 5.9 编码卫生（本步顺手清理）

- 开工时 `court_decision_service.py` 仍残留 4 个 U+FFFD 坏字（`实为` / `产出`
  各被打断一个字），Commit 4 的清理没覆盖到，本步已修。**后端全树 U+FFFD 归零。**
- 修掉解析器把 `ADOPTED_FROM` 等行当作 `PUBLIC_MESSAGE` 续行吞进正文的潜在缺陷
  （D-58），并补了直接断言公开声明纯净的用例。
- 改写 `court_decision_service.py` 两处已过期的文档字符串——它们仍写着
  「`ruling` 恒为 `None`，归一器属 Commit 5」，本步兑现后与代码不符。
- 前端 `client.ts` / `WorldMap.tsx` / `App.tsx` 三个文件的坏字仍未清，
  属 Commit 9 `court-ui` 的模块边界，本步不越界。

---

## 6. Commit 6 `advisory-lines-and-effective-command`

### 6.1 本步范围

落地施工文档 §8.2（命令成本估算与咨询线比对）、§8.3（必测边界）、
§9.2（阳奉阴违三条件与确定性种子）、§9.3（四种偏移幅度）、
§9.4（四个执行入口的可选 `execution_context` 与结构化偏移事件）。

**本步不做**：`TurnPhase.INSUBORDINATION`（Commit 8）、`CourtConstants` 首版数值
（Commit 7）、纪要 API 与 SSE（Commit 8）、前端（Commit 9）、
把数值写进 `default_world.yaml` 并开 `court_enabled`（Commit 10）。

### 6.2 文件变动

| 文件 | 行数 | 状态 |
| --- | --- | --- |
| `backend/app/engine/court_limits.py` | 470 | 新建 |
| `backend/app/engine/insubordination.py` | 529 | 新建 |
| `backend/app/engine/turn_orchestrator.py` | 746 | 修改（原 650） |
| `backend/app/engine/mobilization.py` | 506 | 修改（原 471） |
| `backend/app/engine/diplomacy.py` | 587 | 修改（原 571） |
| `backend/app/engine/combat.py` | 666 | 修改（原 661） |
| `backend/app/engine/hexwar.py` | 1215 | 修改（原 1210） |
| `backend/tests/test_court_limits.py` | 208 | 新建（11 用例） |
| `backend/tests/test_insubordination.py` | 335 | 新建（16 用例） |
| `backend/tests/test_effective_command_integration.py` | 121 | 新建（5 用例） |
| `docs/DECISIONS.md` | 629 | 追加 D-59…D-66 |

仓库内未动：`repositories.py`（`ExecutedCommandRepo` 自 Commit 2 已完备，
本步只是第一个真正的调用方）、`domain/execution.py`（Commit 1 冻结契约）、
`domain/commands.py`、`default_world.yaml`（C-06）。

### 6.3 契约状态

本步**未修改任何契约**：旧 16 个 `ValidationCode` 不增不改；十个 `TurnPhase` 不变；
`Proposal` / `ExecutionContext` / `AdvisoryLimits` 字段一字未动；未新增枚举成员。
四个执行入口只加了**默认 `None` 的可选形参**，默认路径行为与 v1.46 逐字节相同。

### 6.4 公开接口

`court_limits.py`：`FORTIFICATION_LEVEL_MAX`、`action_id_for()`、`EstimatedCommandCost`、
`CommandCostEstimator.estimate(command, world)`、`LimitComparisonService.compare(cost, limits)`
与 `.compare_actual(report, cost, limits)`、`ResourceSnapshot`、`snapshot_resources(world, cid)`、
`measure_actual_cost(*, country_id, turn, before, after)`。

`insubordination.py`：`deviation_seed(*, random_seed, turn, country_id, seat)`（sha256，
**禁用内置 `hash()`**）、`roll_from_seed(seed_hex)`、`InsubordinationEngine(constants)`
与 `.build_context(*, command, world, court_state=None) -> ExecutionContext`。

### 6.5 完成标准自检

| 标准 | 结果 |
| --- | --- |
| 两条咨询线能算出预计值并比对阀值 | 通过 |
| 报告同时保存预计与实际两个口径 | 通过（D-66） |
| `unknown` 不得用 `0` 代替 | 通过（D-60 + 契约层校验） |
| 越线不得自动改命令为 `HOLD` | 通过 |
| 阳奉阴违三条件缺一不可 | 通过（三条各一个反例用例） |
| 种子用 sha256，禁用 `hash()` | 通过 |
| 四个入口默认 `None` 保持 v1.46 行为 | 通过（全套回归不降） |
| 每个偏移发结构化领域事件 | 通过（`court.deviation_applied`） |
| 同种子重放字节一致 | 通过（D-65 口径） |
| 无适用命令时不造动作 | 通过 |
| `court_enabled=false` 与基线一致 | 通过（零偏移用例） |

### 6.6 测试

**基线**：Step 5 后 `pass=727 fail=3` → Step 6 后 **`pass=759 fail=3 skip=0`**，
新增 32 条全绿（咨询线 11、阳奉阴违 16、编排器集成 5），无旧用例回退。
3 条 fail 仍为沙箱无网络导致的 `fastapi` / `hypothesis` 导入失败，与本步无关。

### 6.7 决策记录

| 编号 | 决策 |
| --- | --- |
| D-59 | `FORTIFICATION_LEVEL_MAX = 4` 镜像引擎字面量 |
| D-60 | 阀值与来源任一未知 → 整条线 `UNKNOWN` |
| D-61 | 军务偏移永不碰 `MOBILIZE` |
| D-62 | 掷了没中也留痕，没掷不建记录 |
| D-63 | 两种偏移无需引擎钩子 |
| D-64 | `Proposal` 字段冻结 |
| D-65 | 重放比对前归一三个身份字段 |
| D-66 | 实际口径在 COMBAT 后、AFTERMATH 前量取 |

详见 `docs/DECISIONS.md`。

### 6.8 痕迹提醒

8. **`FINANCE_FOOD` 预计值恒为 0。** 现有命令层动作无一直接扣粮，真实消耗在 UPKEEP；
   零是算出来的真值，不是 fake-zero。若将来加入耗粮动作，估算器需同步补上。

承接痕迹提醒 6（Commit 5 登记）：当时写「阳奉阴违属 Commit 8」，按 §15 路线图
实为 Commit 6，本步已兑现；仅 `TurnPhase.INSUBORDINATION` 枚举成员仍留给 Commit 8。

### 6.9 编码卫生

- 开工前登记的 `app/domain/execution.py:183` 坏字复查已不存在（全树 U+FFFD 为 0），
  无需修改，原登记作废。
- 本步新增的两个模块均通过 U+FFFD 与**非 ASCII 标识符（西里尔字母）**双重扫描；
  后者是 Commit 6 新增的必查项（生成时曾泄出 `если_range` 作为局部变量名，
  它能通过 `ast.parse` 但不应存在，已改为 `legal_range`）。
- 前端 `client.ts` / `WorldMap.tsx` / `App.tsx` 三个文件的坏字仍未清，
  属 Commit 9 `court-ui` 的模块边界，本步不越界。

---

## 7. Commit 7 `trust-readback-and-personnel`

### 7.1 本步范围

按 §15 施工步骤第 7 步：结构化预测、三态应验、信任策略、候补、失效预测、人事审计。
本步与 Commit 8 合并交付（用户指令：「一次性完成 7 8」），但两步的范围、
文件清单、完成标准分开自检，不混账。

同时按附录 A.4 将「`CourtConstants` 首版数值」在本步落地（`court_constants_v1()`），
但**不**写进 `default_world.yaml`、**不**翻 `court_enabled`（属 Commit 10）。

### 7.2 文件变动

| 文件 | 状态 | 行数 |
| --- | --- | --- |
| `app/engine/prediction_evaluator.py` | 新建 | 761 |
| `app/engine/trust_policy.py` | 新建 | 386 |
| `app/engine/personnel.py` | 新建 | 415 |
| `app/engine/memory_bridge.py` | 修改（只接席位私有回读） | 170 |
| `app/domain/constants.py` | 修改（`court_constants_v1()` 首版数值） | 317 |
| `tests/test_prediction_evaluator.py` | 新建（9 用例） | 221 |
| `tests/test_trust_policy.py` | 新建（8 用例） | 258 |
| `tests/test_personnel.py` | 新建（11 用例） | 263 |

### 7.3 契约状态

**未变更。** 具体核对：

- `PredictionStatus`（5 成员）、`RulingDisposition`（3 成员）、
  `ValidationCode`（16 成员）一个字未动。
- `Proposal` / `CourtState` / `CourtSeatState` 未加字段（三者均 `extra="forbid"`）。
- 新增的 `PredictionKind` / `VerdictReason` 是实现级枚举，按 C-04 不入契约（D-68）。
- 旧 16 个 `ValidationCode` 未增未改；未引入 `OVER_FINANCE_LIMIT` / `OVER_INTERIOR_LIMIT`（§8.1）。

### 7.4 公开接口

```
prediction_id_for(*, random_seed, turn, country_id, seat, index) -> str
build_predictions(*, memos, ruling, world, country_id, turn, constants=None) -> list[SeatPrediction]
PredictionEvaluator(constants=None).evaluate(*, predictions, world, country_id, turn,
                                             events=(), effective_command=None) -> list[PredictionVerdict]
TrustPolicy(constants).apply(*, court_state, verdicts, turn, country_id=None) -> TrustApplication
register_predictions(court_state, predictions) -> int
void_pending_predictions(seat_state, *, turn, reason_code) -> tuple[list, list[str]]
PersonnelService(constants).advance_tenure(court_state) -> None
PersonnelService(constants).check_tenure_and_succession(*, court_state, world, turn, signals=()) -> list
PersonnelService(constants).check_dereliction(*, court_state, world, turn, already_replaced=()) -> list
candidate_seed(*, random_seed, turn, country_id, seat, outgoing_person_id) -> str
select_candidate(pool, *, seed_hex, strategy) -> CourtPerson
record_seat_readback_memories(court_state, readbacks, *, turn, skip_seats=()) -> int
```

### 7.5 完成标准自检

| §15 DoD | 结果 | 依据 |
| --- | --- | --- |
| 自由文本案例必为 `INDETERMINATE` | 通过 | `test_free_text_prediction_is_always_indeterminate`：断言 `INDETERMINATE`、`reason_code == FREE_TEXT_NOT_MACHINE_CHECKABLE`、`evidence_event_ids == ()` |
| 信任不改变任何旧结算数值 | 通过 | 信任写入面隔离在 `trust_policy.py`（D-71）；旧用例 759 条零回退 |
| 结构化预测 | 通过 | 四席各自的抽取器 + `metric` 编码（D-69） |
| 三态应验 | 通过 | `HIT` / `MISS` / `INDETERMINATE`，未到期保持 `PENDING` |
| 候补确定性 | 通过 | `test_candidate_seed_is_deterministic`、`test_select_candidate_is_deterministic` |
| 失效预测保留来源 | 通过 | `test_replacement_resets_seat_state_and_voids_predictions` 断言 `invalidated_prediction_ids` |
| 候补池为空不造「无名官员」 | 通过 | `test_empty_candidate_pool_is_a_scenario_error` 断言 `ValueError` |

### 7.6 测试

| 用例文件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tests/test_prediction_evaluator.py` | 9 | 预测 ID 确定性、空 `country_id` 报错、自由文本恒 `INDETERMINATE`、`evaluate` 不改入参、开区间 JSON 往返、军务动作抽取、称病席位不产预测、`resolved` 语义 |
| `tests/test_trust_policy.py` | 8 | 注册只追加、无重复 ID、命中升 / 落空降、`INDETERMINATE` 不动信任、上下夹紧、回读不泄内部值、已结案不留待决、失效保留来源 |
| `tests/test_personnel.py` | 11 | 种子确定性与敏感性、候补确定性、空候补池报错、任期推进、任期老死、失信去职、健康信任不动、同回合不二次更替、更替重置与失效、`VOID_REASON_PREFIX`、在任者不重抽 |

**基线**：Step 6 后 `pass=759 fail=3 skip=0` → 与 Commit 8 合并交付后 **`pass=807 fail=3 skip=0`**，
新增 48 条全绿（本步 28 条：预测 9、信任 8、人事 11）。3 条 fail 仍为沙盒无网络导致的
`fastapi` / `hypothesis` 导入失败，与本步无关。

### 7.7 决策记录

D-67 … D-78 共 12 条，全文见 `docs/DECISIONS.md` 与施工文档附录 A.9。要点：

- **D-67** 开区间用 ∓1e18 哨兵而非 `math.inf`（后者无法通过 `model_dump_json()`）。
- **D-68** `PredictionKind` / `VerdictReason` 是实现级枚举，按 C-04 不入契约。
- **D-69** 离散预测把期望值编进 `metric` 字符串（如 `action:ASSAULT`），不新增字段。
- **D-70** 候补种子用 `outgoing_person_id` 代替 §11.2 字面的 `replacement_count`，
  因为 `CourtSeatState` 是 `extra="forbid"`，无处存计数。
- **D-71** `trust_policy.py` 是信任状态的唯一写入方。
- **D-72** 遗忘漂移每席每回合一次，且在应验增减之前应用。
- **D-73** 被君主驳回的军务提案记 `INDETERMINATE`，不记 `MISS`。
- **D-74** 未出现 `MOBILIZE` 时稳定度预测记 `INDETERMINATE`。
- **D-75** 外务敌意证据通过 `_carry_evidence` 跨回合累积。
- **D-76** 更替时清空 `last_readback`。
- **D-77** `check_dereliction(already_replaced=…)` 用显式入参而非隐式状态。
- **D-78** `court_constants_v1()` 只提供首版数值与 `"seeded"` 策略，不写进场景文件。

### 7.8 痕迹提醒

9. **候补池容量。** 附录要求候补池不得耗尽，合理容量应为
   `ceil(max_turns / tenure_turns) + 失职余量`。施工文档未给公式，
   本步只在候补池为空时抛 `ValueError`（场景不变量错误），
   容量校验留到 Commit 10 `court-rollout-and-stress`。

### 7.9 编码卫生

- 全树 163 个 `.py` 文件通过 U+FFFD 与非 ASCII 标识符（西里尔字母）双重扫描：`CLEAN`。
- 本步扫描抓到两处历史坏字并修复：`tests/test_court_models.py:273` 的文档字符串、
  `app/api/diagnostics.py:214` 的导出文本（后者会进用户可见的诊断导出）。
- 新增模块的对外函数均带 docstring，标注输入、输出、异常。
- 无静默 `except: pass`；无未标注的占位实现。

---

## 8. Commit 8 `court-minutes-api-sse`

### 8.1 本步范围

按 §15 施工步骤第 8 步：固定五段纪要、玩家安全投影、过滤、提交后 SSE、事件名统一。
按 §12.1 组装五段；按 §12.2 与 §14.1 保证 `court-state` 只暴露档位与在任信息；
按 §13.3 让纪要与快照同事务，SSE 只在提交成功后发送。

**本步不做**：前端（Commit 9）、`court_enabled` 翻转与 `CourtConstants` 入场景（Commit 10）、
README 更新（Commit 10）。

### 8.2 文件变动

| 文件 | 行数 | 说明 |
| --- | --- | --- |
| `app/engine/court_minutes.py` | 364 | 新建。按 §12.1 组装固定五段纪要，`minute_id_for()` 用 `sha256` 派生确定性 ID |
| `app/api/court.py` | 142 | 新建。§14.1 的两个只读接口 `court-minutes` / `court-state` |
| `app/api/_projections.py` | 353 → 472 | 新增 `project_court_minute` / `project_court_state` / `project_trust_readback` 与 `_trust_band` / `_trust_direction` |
| `app/api/__init__.py` | 45 → 48 | 注册 `court_router`，沿用既有 `try/except ImportError` 包裹 |
| `app/main.py` | 75 → 77 | 把 `court_router` 加入导入元组与挂载列表 |
| `app/api/diagnostics.py` | 303 → 315 | `_collect` 增 `seat` / `wave` / `court_session_id` / `seat_outcome` 四字段 |
| `app/api/stream.py` | 88 → 93 | COUNTRY_VIEW 过滤增加 `court.minute_created` 的国家隔离 |
| `app/domain/enums.py` | 179 → 181 | `TurnPhase` 插入 `INSUBORDINATION`（第 5 位），共 11 个相位 |
| `app/engine/turn_orchestrator.py` | 746 → 896 | 串起判定→信任→回读→人事→纪要，纪要与快照同事务，提交后才发 SSE |
| `tests/test_court_minutes.py` | 171 | 新建，11 条 |
| `tests/test_court_api.py` | 213 | 新建，9 条 |
| `tests/test_sse_publishing.py` | 改名 | `test_all_ten_…` → `test_all_eleven_phases_published_in_canonical_order`，`range(11)` |
| `tests/test_court_models.py` | 改名 | `…_is_untouched_by_commit_1` → `test_turn_phase_contract_gains_only_insubordination` |

**未改动**：`app/api/turns.py`、`app/api/_sse.py`。§15 把两者列在修改清单里，
但实测既有实现已满足 §14.1 与 §14.2（`AdvanceTurnResult` 的三个新计数由
`TurnResult` 透传，`SSEBroadcaster.publish` 无需改签名），故按
「不得重构已通过验收的代码」保持字节不动，见痕迹提醒 10。

### 8.3 契约状态

| 契约 | 状态 | 说明 |
| --- | --- | --- |
| `TurnPhase` | **已扩展（授权）** | 由 10 个增至 11 个，插入 `INSUBORDINATION`。§3.1 相位表与附录 A.4 明确要求，非擅自变更 |
| `ValidationCode` | 未动 | 仍为 16 个成员，§2 不变量第二条 |
| `PredictionStatus` | 未动 | 仍为 5 个成员，被 `test_court_models.py` 穷举断言 |
| `RulingDisposition` | 未动 | 仍为 3 个成员 |
| `Proposal` / `CourtState` / `CourtSeatState` | 未动 | 三者均 `extra="forbid"`，本步未加字段 |
| `CourtMinute` / `MemoSummary` / `CourtRulingSummary` | 未动 | Commit 2 已冻结，本步只做组装与投影 |
| `AdvanceTurnResult` | 已扩展（授权） | 新增 `court_calls_ok` / `court_calls_sick` / `court_repairs`，§14.1 明确要求 |
| SSE 事件名 | 已扩展（授权） | 新增 `court.minute_created`，§14.2 明确要求 |
| `default_world.yaml` | 字节未动 | C-06，两份副本仍由 `test_hex_upgrade.py` 校验同步 |

### 8.4 公开接口

```
minute_id_for(*, simulation_id, turn, country_id) -> str
advisory_line_texts(limits) -> list[str]
build_court_minute(*, simulation_id, country_id, turn, session_id, seat_results, limits,
                   ruling, official_command_id, line_report=None, deviations=(),
                   readbacks=(), replacements=(), created_at=None) -> CourtMinute
project_court_minute(minute) -> dict
project_court_state(court_state) -> dict
project_trust_readback(readback) -> Optional[dict]
COURT_REDACTED_DEVIATION_FIELDS == ("rng_seed", "rng_roll")
```

HTTP（§14.1）：

```
GET /api/simulations/{simulation_id}/court-minutes?turn={int}&country_id={str}
GET /api/simulations/{simulation_id}/court-state?country_id={str}
```

### 8.5 完成标准自检

| §15 DoD | 结果 | 依据 |
| --- | --- | --- |
| 事务失败无 minute SSE | 通过 | 纪要写入与快照同一写事务（§13.3）；`court.minute_created` 在提交后发布（`turn_orchestrator.py:794`） |
| 同回合同国只有一份纪要 | 通过 | 确定性 `minute_id` + `INSERT OR REPLACE`（D-79）；`test_same_turn_same_country_yields_one_minute_id` |
| 历史查询稳定 | 通过 | `list_by_turn` 按 `country_id` 升序，`list_for_country` 按 `turn` 升序 |
| 固定五段 | 通过 | `test_minute_carries_all_five_sections` |
| 玩家安全投影 | 通过 | `test_project_court_state_never_leaks_internals` 递归扫全树 |
| 事件名统一 | 通过 | `stream.py` COUNTRY_VIEW 放行 `court.minute_created` |

### 8.6 测试

新增 20 条（纪要 11 + 投影 9），全绿。重点用例：

- `test_memo_summaries_exclude_monarch_and_are_one_per_minister` — §12.1 第一段只收四臣。
- `test_summaries_sorted_by_urgency_desc` — §12.1「按急迫度降序，同级按固定席位顺序」。
- `test_sick_seat_summary_has_no_urgency` — 称病不伪造急迫度。
- `test_unknown_limits_render_as_unknown_not_zero` — §8.2「禁止用 0 代替不知道」。
- `test_projection_layer_is_pure_python` — 源码级断言投影层不出现 `fastapi`，
  既守住模块边界，也保证本文件在无网沙盒里可测。
- `test_project_court_minute_strips_rng_fields` — D-84。

### 8.7 决策记录

D-79 … D-85（本步）与 D-86 … D-88（跨步修正与发现），详见 `docs/DECISIONS.md`。

### 8.8 痕迹提醒

- `api/turns.py` 与 `api/_sse.py` 本步未改，理由见 DECISIONS 痕迹提醒 10。
- §3.2 的 UPKEEP 前置顺序仍未修，自 Commit 4 起原样留存。
- 前端三处坏字仍未清，属 Commit 9 模块边界。

### 8.9 编码卫生

全树 163 个 Python 文件通过 U+FFFD 与西里尔字母双重扫描，均为零。
本步顺手修复了两处历史坏字（各一个汉字被截断成替换符）：

- `app/api/diagnostics.py:214` — 诊断导出的「军事动作（N）：」分隔符，
  按下一行「外交：」的同样句式补回。该行**会进入用户可见的导出文本**。
- `tests/test_court_models.py:273` — 测试文档字串。

### 8.10 已知偏差：本步施工事故记录

本步施工中途碰到两次沙盒异常，已全部恢复，**交付物未受影响**，但值得登记：

1. **文件系统整体丢失。** 构建途中 `find /data -type f | wc -l` 返回 `0`，
   整个工程消失，但沙盒进程存活。靠**上一步已交付的 Step 6 ZIP** 回传恢复，
   基线重验为 `pass=759 fail=3`。
   经验：**已交付的 ZIP 就是可用的备份**；`mv src dst` 在 `dst` 已存在时会静默嵌套，
   需经临时路径中转。
2. **延迟写入回放。** 丢失前发出的写入在恢复后被重新落盘，
   导致 `prediction_evaluator.py` 一度变成 958 行——前 760 行是完整实现，
   后面又追加了一份重建中的副本。已截回 760 行并 `ast.parse` 验证。
   经验：**沙盒异常后先审计全树行数，再决定重建什么**。
3. **写入静默丢失。** 两次并行写入返回空结果但文件未落盘；
   另有一次 `sed` 修改被随后一个读到旧内容的脚本覆盖。
   因此本步所有批量修改改用**自验证补丁脚本**：写完重新读盘并断言，
   输出 `ALL_PERSISTED` 才算数。


## 9. Commit 9 `court-ui`

### 9.1 本步范围

前端接入五席朝议：契约类型、归一化、两个新接口、SSE 新事件、状态钩子、
「朝议」页签与 CourtMinutesPanel、样式、坏字清理、单测与 e2e。

**本步未改任何后端文件。** 后端回归仍为 `pass=807 fail=3 skip=0`（那 3 条是环境缺
`fastapi` / `hypothesis` 的永久项，与本步无关）。

### 9.2 文件变动

| 文件 | 动作 | 职责 |
| --- | --- | --- |
| `frontend/src/types.ts` | 改 | `TurnPhase` 加 `INSUBORDINATION`（十一阶段）；`AgentCallProjection` 加 `seat/wave/courtSessionId/seatOutcome`；新增 17 个朝议类型 |
| `frontend/src/features/countries/courtView.ts` | **新** | 纯逻辑层：固定五段、排序、徽标、回合选取、合并、君主/大臣拆分 |
| `frontend/src/api/normalize.ts` | 改 | 12 个朝议归一化函数 + `normalizeAgentCall` 扩展 |
| `frontend/src/api/client.ts` | 改 | `getCourtMinutes()` / `getCourtState()` |
| `frontend/src/api/sse.ts` | 改 | `court.minute_created`；`turn.phase_changed` 与旧 `phase.changed` 共存 |
| `frontend/src/i18n/labels.ts` | 改 | 10 本朝议词典 + 10 个包装函数；阶段词加「阳奉阴违结算」 |
| `frontend/src/hooks/useSimulationState.ts` | 改 | **国家主状态只用君主调用**；五席调用单独存；拉纪要与席位状态 |
| `frontend/src/features/countries/CourtMinutesPanel.tsx` | **新** | 固定五段展示、回合切换、徽标、席位条 |
| `frontend/src/features/countries/CountryDrawer.tsx` | 改 | 新增「朝议」页签（第二位） |
| `frontend/src/App.tsx` | 改 | 把纪要/席位状态/回放回合传给抽屉 |
| `frontend/src/styles.css` | 改 | 纪要卡片、席位条、信任档位、焦点描边、移动端 |
| `frontend/src/features/map/WorldMap.tsx` | 改 | 仅注释坏字修复 |
| `frontend/tests/unit/pureLogic.test.ts` | 改 | 追加 24 条朝议用例 |
| `frontend/tests/e2e/court-minutes.spec.ts` | **新** | 3 条 `test.skip` 冲烟 |

`TurnController.tsx` 未改：它读 `TURN_PHASES.length`，阶段数从 10 变 11 后自动显示
「阶段 N/11」，阶段名走 `turnPhaseLabel`。不为了对齐文件清单而做无意义修改。

### 9.3 契约状态

未改动任何后端契约。前端类型层对后端投影做了**两处故意的字段白名单收紧**（D-90）：
`ExecutionDeviationProjection` 不声明 `rng_seed`/`rng_roll`，`ReplacementRecordProjection`
不声明 `trust_after_reset`。这是收紧不是扩张，不构成契约变更。

### 9.4 公开接口

```
GET /api/simulations/{sim}/court-minutes?turn=&country_id=   -> getCourtMinutes()
GET /api/simulations/{sim}/court-state?country_id=           -> getCourtState()
SSE court.minute_created {simulation_id, turn, country_id, minute_id} -> onCourtMinute
```

`useSimulationState()` 返回值新增：`seatCallsByCountry`、`courtMinutes`、`courtStates`、
`courtUnavailable`、`refreshCourtMinutes`。原有返回字段一个没改名、一个没删。

### 9.5 完成标准逐条对照

| §15 DoD | 结果 | 依据 |
| --- | --- | --- |
| 五段可读 | 通过 | `buildCourtMinuteSections` 恒返 5 段且顺序固定，空段也占位（单测两条） |
| 历史回放正确 | 通过 | `mergeMinutes(..., {replay:true})` 原样返回；回放时 `refreshCourtMinutes` 直接 return |
| 旧地图/时间线/君主状态不回归 | 通过 | 国家主状态改走 `monarchCallOf`；旧无 seat 记录仍被当作国家状态 |
| 无 raw prompt 渲染 | 通过 | 面板只读纪要投影字段，不碰 `agentCall.rawResponse`；e2e 另加一条断言 |
| 信任只给档位 | 通过 | 类型层根本没有浮点信任字段可渲染 |
| 颜色不是唯一状态表达 | 通过 | 每个 `CourtBadge` 必带 `label`；单测逐条断言非空 |
| 键盘可聚焦 | 通过 | 卡片/条目 `tabIndex={0}` + `:focus-visible` 描边 |

### 9.6 测试

- 后端回归：`pass=807 fail=3 skip=0`，与 Step 8 基线一致（本步未改后端）。
- 前端：`tests/unit/pureLogic.test.ts` 新增 **24 条**朝议用例；`tests/e2e/court-minutes.spec.ts` 新增 3 条 `test.skip`。
- **前端套件本次未在沙盒内执行**：沙盒无网络、无 `frontend/node_modules`、无 `tsx`；
  试过 Node 24 原生 TS 剥离直跑，报 `ERR_MODULE_NOT_FOUND`（ESM 不做无扩展名解析）。
  本文不声称前端套件已绿。验证方法见 README：`cd frontend && npm i && npx tsx tests/unit/pureLogic.test.ts`。

### 9.7 决策记录

D-89…D-98，全文见 `docs/DECISIONS.md`。

### 9.8 痕迹提醒

- 后端 `/court-minutes` 仍会返回 `trust_after_reset`；前端类型与归一化双层丢弃。
  要从源头剔除得改 `_projections.py`，属后端，不在本步范围。
- §14.3 列的 `features/turns/TurnController.tsx` 与 `App.css` 在本仓库实际是
  `components/TurnController.tsx` 与 `styles.css`（D-91）。
- 场景的 `court_enabled` 仍为 false，所以「朝议」页签现在会显示「尚无朝议纪要」。
  翻开开关是 Commit 10 的事。

### 9.9 编码卫生

- 前端 `src/` 下 U+FFFD **归零**（修前 6 行：App.tsx ×3、client.ts ×1、WorldMap.tsx ×2）。
  实际比早前记录的 4 处多，且多为多字节丢失（单处最多 5 个替换符）。
- WorldMap.tsx:146 的注释有两处缺字，无法逐字还原，整句重写为
  「格级索引：键与后端 hex_grid 的键名一致（"q,r"）」。仅注释，不改行为。
- `normalize.ts` 与 `client.ts` 各新增一个**文件中部的 `import type` 块**，
  跟随仓库已有先例（`normalize.ts` · 步骤 11 Package J 块），保持每步新增内容自成一段。
  ruff 不管 TS；若将来引入 ESLint 并开 `import/first`，需一次性上提。

### 9.10 已知偏差

1. 前端单测与类型检查未在本环境执行（无依赖）。`npm run typecheck` 尚未验证。
2. e2e 全部 `test.skip`，与 `skeleton.spec.ts` 同一先例；需真实后端 + 至少推进 1 回合才能跑。

## 10. Commit 10 `court-rollout-and-stress`

### 10.1 目标
五席朝廷种子、常数与初始化路径完整落地；50 回合压力测试全部通过。

### 10.2 交付清单
- `.env.example`：新建，涵盖全部环境变量（含 `LLM_COURT_MODE`）
- `scenarios/default_world.yaml`：追加 `court_constants` + `courts` 块（8 个国家，5 席候补池）
- `backend/tests/test_court_50_turns.py`：新增 6 个朝廷压力测试
- `backend/tests/test_stress_50_turns.py`：扩展 court_minutes 表空断言
- `backend/app/domain/world.py`：`_courts_from_seeds()` + `from_scenario` 初始化朝廷
- `backend/app/scenarios/loader.py`：§D-102 court_enabled=false 时剧前验证完成后尹去 courts/court_constants
- `README.md`：能力表、阶段顺序、测试基层线、环境变量表均更新

### 10.3 测试基层线
`pass=813 fail=3 skip=0`（fail=3 均为环境依赖缺失）

### 10.4 限制项（§17.3 门槛）
- `court_enabled` 在 `default_world.yaml` 中保持 `false`。
- 候补池种子已就绪，等 fail=0 后再翻开关。
- 前端套件不可在河繹中验证（Node 24 内置 TS 加载模式小加问题）。

### 10.5 已知子模块
- `_courts_from_seeds()`: CourtSeed → CourtState 初始化（信任初始値来自 court_constants.trust.initial）
- `loader §D-102`: court_enabled=false 时在验证后屁去 courts/court_constants，测试推断仍能检测不存在国家
- YAML 又山花括号问题：_SCENARIO_TEMPLATE 为普通字符串非 f-string，`{{` 不能展开 — 已修正
- MONARCH 候补必须携带 monarch_persona（Pydantic 校验无差别对待在任者与候补）

### 10.6 关键决策记录
D-99 … D-108（详见 docs/DECISIONS.md）

## 11. 2026-08-09 运行故障修复：提示词/校验器契约对齐

- 当前真实状态：`scenarios/default_world.yaml` 已为 `court_enabled: true`；旧 D-108 仅是历史记录。
- 排除项：回合 3 的上游 502 `no usable accounts available` 及继发 `NO_MEMO_BLOCK`，未修改业务逻辑。
- 根因：正式大臣提示词要求中文复合键/自然语言结构，解析器按附录 A–D 接受英文 `key=` 结构；旧修复轮未重贴完整模板并会改坏 `SEAT`。
- 修复：新增 `memo_prompt_contract.py` 作为正式渲染器与修复器共用的逐字契约；四席专属仪表盘、合法动作、文本上限、君主裁断三行及信任/往绩接线同步对齐附录 A–E。
- 解析策略：保持严格英文席位值，不增加中文别名。
- 运行证据：回合 1–2 共 64 条大臣调用全部进入一次修复，19 条完成、45 条称病；回合 3 传输失败另案排除。
- 回归：朝廷链路 151/151 通过；可直接执行的无 pytest 测试 473 条通过，两个受全局状态污染的集成用例独立进程复跑通过；`compileall` 通过，U+FFFD 为 0。
- 环境限制：沙盒未安装 `pytest`、`fastapi`、`hypothesis`，不声称完整官方 pytest 套件已执行。
- 详细复盘：`docs/RUN_DIAGNOSIS_2026-08-08.md`。
- 新决策：D-109～D-112。


## 12. 2026-08-09 随机场景五席朝廷补齐与二次缺陷修复

### 12.1 审计结论

随机六边形路径原先是 `WorldSetup → buildHexScenario → POST /api/simulations`，但 `buildHexScenario()` 只输出国家、地区和旧引擎常量，遗漏了 `court_enabled`、`court_constants` 与 `courts`。因此默认 YAML 已启用五席时，随机创建与五套静态预设仍会静默退回旧单领袖路径。

本轮同时发现并修复两项真实缺陷：

1. `backend/app/scenarios/default_world.yaml` 是根场景的陈旧副本；`balance.py` 的回退路径和三个校验脚本会读到未启用朝廷的同名世界。
2. 删除模拟的 API 私有表清单遗漏 v2.0 新表 `executed_commands` 与 `court_minutes`，会留下孤儿执行审计/朝议纪要。

### 12.2 实现

- 新增 `frontend/src/features/setup/courtScenario.ts`：独立、确定性的朝廷种子材料化器。它使用与 `court_constants_v1()` 逐字段一致的常量，为每个随机国家生成五席在任者、合法君主人格镜像，以及按 `floor(max_turns / tenure) + 1` 计算的候补池。
- `hexWorldGen.ts` 直接输出已启用的完整五席场景；`WorldSetup.tsx` 对静态预设再作一次幂等补齐，避免旧浏览器缓存绕过升级。
- 重新生成 `hex_small / medium / large / aggressive / balance` 五份 JSON 快照。
- 随机人格只使用已登记的信念/性情词典，随机君主采用中性头衔；不再依赖提示词渲染的泛化回退文案。
- 同步根 `scenarios/default_world.yaml` 与 `backend/app/scenarios/default_world.yaml`，并把原有“仅比 hex_center”的测试升级为逐字一致性检查。
- `SIMULATION_SCOPED_TABLES` 与 `delete_simulation_scoped_rows()` 集中到 `persistence.database`；API 复用该函数，DDL 回归测试自动核对所有带 `simulation_id` 的表。

### 12.3 新增回归

- `frontend/tests/unit/generatedCourtScenario.test.ts`：同种子确定性、全五席、候补量、君主人格镜像、幂等升级。
- `backend/tests/test_generated_hex_court_scenarios.py`：五份预设经真实 loader / WorldState 初始化，词典覆盖、每国五席、首回合 `5 × N` 逻辑席位记录与纪要。
- `backend/tests/test_simulation_cleanup.py`：新审计表删除、保留其他模拟的数据、DDL 覆盖完整性。
- `backend/tests/test_hex_upgrade.py`：两份默认 YAML 全文同步与朝廷字段存在性。

### 12.4 本轮验证

- 五份随机预设：全部通过真实 `load_scenario_dict()` 和 `WorldState.from_scenario()`。
- 多个动态种子（4/6/8 国，1/24/50 回合）通过场景加载与五席初始化。
- 随机 4 国、50 回合压力运行通过：200 份朝议纪要、51 份快照、1800 次桩传输调用；候补未耗尽。
- `compileall backend/app backend/tests`、随机生成器 TypeScript 严格检查、前端纯逻辑契约检查均通过；文本 U+FFFD 扫描为 0。
- 环境仍未安装项目的 `pytest`、`fastapi`、`hypothesis` 或前端 `vitest` 依赖，因此不声称完整官方套件已在当前沙盒执行。

### 12.5 关联决策

D-99（公式纠正）与 D-113～D-115，见 `docs/DECISIONS.md`。

---

# Step 11 —— `court-step1-closeout`（G1–G6 并集收口）

日期：2026-08-19。状态：已交付。

## 11.1 本步范围

把第一步编码施工文档的 G1–G6 验收与程序已落地、文档未写明的升级做成并集后收口，作为进入升级方案第二步（机制 09–15）的门槛。

**保留、不回退的未登记升级**

- `memo_prompt_contract.py`：四席 `<MEMO>` 与修复轮共用逐字契约（D-109）。
- `prompt_guardrails.py`：主提示与修复提示共用指令边界。
- 四席仪表盘内的公开全局地图（仍是子区块，不是第八段）。
- `scenarios/default_world.yaml` 的 `court_enabled: true`（D-112）。

**本步新做**

- 段头断言改为匹配独立 `\n[CONSTRAINTS]\n`，避免护栏点名段名时误伤。
- `ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL = 3000`（默认世界实测外务 2496）。
- `backend/tools/check_persona_coverage.py`、`smoke_seat_prompt.py`、`smoke_court_memos.py`。
- `frontend/tests/unit/pureLogic.test.ts` 改用 Node 内置 `node:test`。
- `frontend/tests/e2e/court-minutes.spec.ts` 三条 skip 实装；无后端时打静态夹具。
- 施工文档附录 A.13；本条决策记为 D-116。

## 11.2 占位清单

删除「四席正式渲染器仍为 stub / 君主看不到奏报」条目。下列痕迹仍只登记、不实现：

1. 民食需求量公式缺失。
2. `WarCostFacts` / `ScoreFacts` 已删，附录 B 前线成本细项失据。
3. `FINANCE_FOOD` 预计值恒 0。
4. 政变只有 `PoliticalReplacementSignal` 接口。
5. `narrator.py` 仍为步骤 1 占位。

## 11.3 测试基线

沙盒内置运行器实测：`pass=877 fail=0 skip=3`。先前两条非环境性红测已清零。3 条 skip 为缺 `fastapi` / `hypothesis` 的环境性模块，不计入本步差距。前端 `node:test`：纯逻辑 65 + 朝议夹具契约 3，全绿。Playwright 浏览器未装，正式 e2e 需在本地 `npx playwright test`。

## 11.4 关联决策

D-109 题旨保持「机器模板单一真源」。接线、启用、护栏、地图、预算与前端套件收口见 D-116。

---

# 12. 第二步 · 世界层（编码 agent A）

> 本章只记 A 段（机制 09/10/12/13）。朝廷与呈现层（机制 11/14/15）由 B 自行追记，
> 双方不交叉写对方段落。决断号段：A = D-117…D-149。

## 12.1 Commit A0 `fix-deferred-domestic-effects`（已交付）

| 项 | 内容 |
|---|---|
| 提交名 | `fix-deferred-domestic-effects` |
| 范围 | 冻结契约 §5.6 / 施工文档 A §十二 Commit A0 |
| 新基线 | **`BASELINE_A0` = `pass=887 fail=0 skip=3`**（详 `docs/BASELINE_A0.md`） |
| 决断 | D-117、D-118、D-119、D-120、D-121 |

新建：

- `backend/app/engine/deferred_effects.py` — `apply_deferred_domestic_effects(world, turn, seq_start=0)`：
  兑现 `apply_on_turn == turn` 的内政欠账（扣 `stability_cost` → 扣 `shortfall_manpower`
  → 发 `domestic.deferred_effect_applied` → 出队）。不按 `reason_code` 分支。
- `backend/tests/test_deferred_domestic_effects.py` — A0 验收 10 条。
- `docs/BASELINE_A0.md` — 新基线、增量构成、受影响旧用例清单、复现方式。

修改（只动 `engine/`，未触碰 `agents/` / `api/` / `frontend/`）：

- `backend/app/engine/turn_orchestrator.py`
  - UPKEEP **最前**插入兑现调用，早于 `economy.apply_upkeep()` 的税收与人口结算（D-117）。
  - 阶段 B 的决策副本 `world_for_decisions` 同样跑一次，保证朝议看到的是已付账的世界（D-117）。
  - 补齐 `ExecutionContext.deferred_domestic_effects` → `world.deferred_domestic_effects`
    的接线，按 `country_id` 字典序入队、按 `effect_id` 去重（D-118）。
  - `phase_results["UPKEEP"]` 改为兑现事件 + 经济事件之和（D-119）。

## 12.2 与施工文档的偏差（本步唯一一项）

施工文档 A §一 把 `insubordination.py:305` 记为欠账的「唯一生产点」、并指出「无消费点」。
实测补充：该处只往 `_Workspace.deferred` → `ExecutionContext` 写，
**全仓库没有任何一处写过 `WorldState.deferred_domestic_effects`**（验证命令：
`rg -n "deferred_domestic_effects|apply_on_turn" backend/app`）。即生产端与消费端双方都断了，
只补消费点会得到一段永远不被触发的死代码。按 D-118 在 A0 内一并补齐，只动 A0 已授权的
`turn_orchestrator.py`。

其余八项基线事实与文档逐项吻合：`DeferredDomesticEffect` 字段形状、
`WorldState.deferred_domestic_effects` 容器、`apply_on_turn = 命令回合 + 1`、
`interior_deferred_stability_cost = 0.02`、UPKEEP 阶段结构、旧基线 `pass=877 fail=0 skip=3`。

## 12.3 本步未动（保留给后续 commit）

A1–A6 全部未开工；所有平衡数值仍为 `~`，待 A6 统一标定。
对 B 的请求 `X-A-1`…`X-A-5` 尚未发出，不在 A0 范围。

## 12.4 测试基线

`BASELINE_A0`：`pass=887 fail=0 skip=3`（旧 877 条零回归，+10 全为 A0 新增）。
3 条 skip 仍为缺 `fastapi` / `hypothesis` 的环境性模块。后续断言不得写死 877/887（D-121）。

## 12.5 Commit A1 `civ-contracts-and-ruleset`（已交付）

### 本步范围

三件事：把 §4 的契约落成可导入的代码；把 `classical` 规则集跑通；把十个挂钩点接上编排器。
全部世界层钩子在本步仍为空桩（`ruleset_id == ""` 时一律返回空列表），A2–A5 逐个填实。

- `domain/`：新增 `modifiers.py`、`visibility.py`、`ruleset.py`、`civ.py`，及四个 B 专属空桩
  `tech.py`、`legacy_policy.py`、`relations_ledger.py`、`visibility_court.py`；改动 `enums.py`（六个 §4.1 枚举 +
  `MilitaryAction.BLOCKADE`）、`world.py`（十一个 §4.2 容器，共 31 个字段）、`constants.py`、`models.py`。
- `engine/`：新增 `modifier_providers_world.py`、`modifier_providers_court.py`、`civ_world_hooks.py`、
  `civ_court_hooks.py`、`registry_bootstrap.py`。
- `scenarios/`：新增 `rulesets/classical/{manifest.yaml,world.yaml}`；`loader.py` 六处改动（含
  `Scenario.ruleset_id`、公开的 `validate_reign_span()`、`_validate_ruleset()`）。
- `persistence/snapshots.py`：新增 `_LEGACY_CIV_DEFAULTS`（D-130）。
- `engine/turn_orchestrator.py`：七处改动，全为接线。**本文件自此对 A、B 双方冻结**。

### 冻结的十钩调用序

UPKEEP：⓪ `apply_deferred_domestic_effects`（A0）→ ① `bootstrap_registries()` +
`turn_modifiers(world, new_turn)`（长度记入 `phase_results["CIV_MODIFIERS"]`）→
② `apply_population_turn` → ③ `apply_cell_taxation` → ④ `apply_trade_turn` →
⑤ `advance_construction` → 继而 `economy.apply_upkeep`（位置理由见 D-128）→ ⑥ `run_court_upkeep_hook`。
DECISION 三波之后：先遍历所有国家调 `apply_civ_allocation`，**再**遍历所有国家调
⑦ `maybe_run_policy_shift`（两个循环必须分开，D-128）。
AFTERMATH：① `apply_war_damage` 早于 `occupation_engine.apply_occupation` → 旧链路不变 →
② `run_court_aftermath_hook`。SNAPSHOT ① 零行改动：`payload_json=dump_world(world)` 已序列化全部十一个容器。

三波朝议与旧链路一个字没改；未新增相位，未重排相位，11 个相位名与次序原样。

### 新增回归

三个文件共 80 条：`tests/test_civ_contracts.py`（30）、`tests/test_civ_ruleset.py`（35）、
`tests/test_civ_orchestrator_wiring.py`（15）。

第三个文件专治一个盲区：接线是本步的全部价值，但因为钩子都是空桩，删掉编排器里任意一行
调用，其余 952 条测试没有一条会变红。做法：把编排器命名空间里的十二个名字各包一层探针
（包真函数、转发参数与返回值，行为零改动），跑真回合，只断言调用次数与先后次序。
不用源码字符串匹配：匹配只能证明函数名出现在文件里，证明不了它在运行时真的被调用。
覆盖：十个钩子全部命中且一回合一次（拨付与国策改弦按国数）、幂等重放不重跑任何钩子、
UPKEEP 内部次序、`bootstrap` 紧贴采集（下标差恰好为 1）、全局拨付早于全局国策改弦、
相位间次序，以及 `turn_modifiers` 缓存的七条行为（同回合同一对象、新回合重采、跳回旧回合重采、
模拟间隔离、规则集关闭时不调 provider、`reset_registries` 连带清空、无 `simulation` 的假世界不报错）。

### 测试基线

`BASELINE_A1`：`pass=967 fail=0 skip=3`（日志 `/data/baseline_a1_wired.log`）。
`BASELINE_A0` 的 887 条零回归，+80 全为 A1 新增，因此本次基线更新仍是纯追加。
3 条 skip 依旧是缺 `fastapi` / `hypothesis` 的环境性模块。断言不得写死 877/887/952/967（D-121）。

两处基线用例因契约而改，均非回归：`test_military_action_enum_covers_ten_values` 的 10 → 11（D-125）；
`test_simulation_max_turns_clamped_to_50` 随 `MAX_TURNS_LIMIT = 1000` 调整（D-127）。

### 已知代价（需裁断）

D-129：阶段 B 的决策副本重跑 `apply_deferred_domestic_effects` 与 `economy.apply_upkeep`，
但**未**镜像四个 civ 钩子。A1 阶段零差异（钩子全是空桩）；等 A2 的 `apply_cell_taxation`
真往库房写钱之后，大臣同回合看到的库房会少掉本回合税收。不会超发或负库房（§5.4 的
`available` 取权威世界），但与 §3.2/G1 的字面要求有出入。因编排器已冻结，此事 A2 无法自行补救；
若要镜像，必须同时给 `turn_modifiers` 的缓存加世界身份判别（副本先于权威世界落键）。

### 本步未动

未进 `api/`、`agents/`、`frontend/` 一行。所有平衡数值仍为 `~`，待 A6 统一标定；
`test_classical_clamp_bounds_are_still_unset_until_a6` 将在 A6 按计划变红。
A2 接手的遗留项：`loader.py` 里 `hex_cells` 两种形式与 `cell_state` 的种子填充。

### 对 B 的请求

`X-A-1` `api/simulations.py:59` 的 `le=50` → `MAX_TURNS_LIMIT`；`X-A-2` `ScoreFacts` 接线；
`X-A-3` `FINANCE_FOOD` 接线；`X-A-4` `BLOCKADE` 与 `country_blockade_targets()` 渲染；
`X-A-5` `CreateSimulationRequest.ruleset_id`；`X-A-6` API 直供 `max_turns` 的路径不经过
`load_scenario_dict`，D-208 在那里未被强制，请调已导出的 `loader.validate_reign_span(max_turns, ruleset)`。

### 关联决策

D-122（可见性 31 条路径）、D-123（`progress` 为派生量）、D-124（`raw_value` 现推）、
D-125（`BLOCKADE`）、D-126（bootstrap 幂等与同住）、D-127（`MAX_TURNS_LIMIT` 惰性导入）、
D-128（`turn_modifiers` 回合缓存、civ 钩子先于 `economy.apply_upkeep`、两个 DECISION 循环分开）、
D-129（决策副本未镜像，待裁断）、D-130（`_LEGACY_CIV_DEFAULTS` 分表）、D-131（地形产出必填可空）。

---

## 第二步 · Commit B0 `court-civ-view-scaffold`（编码 agent B）

### 交付物

| 文件 | 状态 |
| --- | --- |
| `backend/app/agents/lexicon.py` | 新建。术语键七种形式 + 三档兜底链 + 警告聚合（纯函数，只导 `domain.enums`） |
| `backend/tests/_court_baseline_fixture.py` | 新建。基线夹具，测试与 smoke 工具共用（D-155） |
| `backend/tests/test_court_civ_views.py` | 新建。27 项：术语 16 / 朝廷可见性 5 / 长局人事 6 |
| `backend/tests/test_seat_prompt_baseline.py` | 新建。12 项体量基线与预算硬墙 |
| `backend/tools/smoke_seat_prompt.py` | 四席 → **五席**（君主走 `compile_decision_package` + `render_prompt`） |
| `frontend/src/types.ts` | 补 `BLOCKADE`；新增 A1 六枚举、`CivTermProjection`、`CountryCivProjection`、`civ?`、`rulesetId?` |
| `frontend/tests/unit/courtCivScaffold.test.ts` | 新建。14 项，直读 `enums.py` 逐字比对 |
| `docs/BASELINE_B0.md` / `docs/BALANCE_LEDGER.md` | 新建 |

**本步未动：**`domain/` 与 `engine/` 一行未改（B0 约束）；`src/api/normalize.ts` 未动（兼容模式逐字不变）。

### 与施工文档 B 不符之处（代码为准）

1. 基线锚点是 `BASELINE_A1`，不是文档写的 `BASELINE_A0`（887）。按 D-121 不硬编测试数。
2. 朝廷钩子的真实函数名是 `run_court_upkeep_hook` / `run_court_aftermath_hook`，不是契约页写的 `on_upkeep_court` / `on_aftermath_court`。
3. `turn_orchestrator.py` 的 token 常量导入/消费行是 **52 / 296**，不是 38 / 280。
4. 候补池住 `domain/court.py`（`candidate_pool`）+ 逐国情境 YAML，不在 `engine/personnel.py`。
5. `compile_decision_package` 是**仅关键字**参数（可收 `turn=` / `baselines=`），文档的位置参数写法不可用。
6. `render_seat_prompt` 对 `MONARCH` 抛 `ValueError`；且 `compile_court_view` 对缺 `advisory_limits` 的君主**也**抛 `ValueError`。两个异常同型，包在同一个 `pytest.raises` 里会让断言因错误的理由变绿——B0 当场踩了，已在测试与工具里把 view 编译提到 try 外。
7. `api/simulations.py:59` 仍为 `le=50`（`X-A-1` 未落地）。

### 实测体量（详 `docs/BASELINE_B0.md`）

四臣 2144–2496 tokens（外务最紧 2496）；君主 4788，`trimmed_sections == []`；奏报块 874；**文明层余量 1212 tokens**（`6000 - 4788`，门槛 400）。
`TAIL_REMINDER` 已占 112/120，B1–B4 往尾部提醒加字会直接顶破单段预算。

一个观察（未写成断言）：`call_budget.input_tokens_by_seat` 记 1200，而实测四臣已 2144+、君主 4788。代码里无任何处拿它做硬限制，它是成本估算位。真预算墙是 `TOTAL_BUDGET`。该字段在 `default_world.yaml`（B 禁改），若要校正需 A 侧动手。

### 对 A 的请求

`X-B-1`：G-6（一局 = 一朝）要求 `tenure_turns_by_seat[MONARCH] ≥ max_turns`，而 `scenarios/default_world.yaml` 当前是 **MONARCH 24 vs max_turns 50**——G-6 此刻处于违反状态。G-6 明确要求只能改情境数据修正，而该文件在 B 的永不触碰清单上，请 A 侧将 MONARCH 的 `tenure_turns_by_seat` 提到 ≥ `max_turns`（或说明为何 G-6 不适用于默认情境）。现状已由 `test_g6_one_game_one_reign_is_unmet_in_default_scenario_pending_x_b_1` 钉住，该用例将在 `X-B-1` 落地时按计划变红。

沙箱无 `pytest` / `fastapi` / `sqlalchemy`，`tools/run_tests.py` 为权威跑法；3 项 skip 源于缺 `fastapi` / `hypothesis`。

### 关联决策

D-151（扁平/嵌套双形式与 `LEXICON_AMBIGUOUS`）、D-152（±5% 宽容带）、D-153（不往全局可见性表写哨兵）、D-154（`MIN_CIV_HEADROOM_TOKENS = 400`）、D-155（基线夹具唯一）、D-156（三档兜底与 `EMPTY_KEY_TERM`）、D-157（`BUILTIN_TERMS` 只覆 A1 两枚举、用中立词）、D-158（前端枚举由测试强制）、D-159（G-6 缺口记录不绥靖，→ `X-B-1`）。


---

# B5 Agent B continuation — 2026-08-26

> 累积追加：不改写上方历史状态。本节是当前 B5 状态真源之一。

## 本轮 B 自有施工

- 随机六边形世界的场景材料化改为 `MONARCH = max_turns + 1`，适配现有“先递增、后 `>=` 检查”的人事语义；五份前端预设快照同步更新。
- 完整朝廷包若仍带过短君主任期，不再被幂等快路径错误接受，而会确定性升级。
- 前后端生成世界测试增加 D-209 边界断言。
- 新增 `scripts/court_b5_release_gate.py` 与 `docs/B5_RELEASE_GATE.*`，把普通绿色回归未覆盖的跨层接缝独立设门。

## 实测

- 后端全量：`1193 pass / 0 fail / 3 skip`
- B5 closeout：`17 / 0 / 0`
- 生成世界朝廷快照：`2 / 0 / 0`
- `compileall`：PASS
- 提示词 smoke：PASS
- B 层 50 回合确定性探针：PASS
- 改动 TS 文件严格编译 + D-209 运行 smoke：PASS

## 当前结论

**NO-GO。** B 自有生成世界 D-209 已修复；整体 B5 仍受 `X-B-2-ALLOCATION-HOOK`、`CONTRACT-ALLOCATION-MEMOS`、`X-B-3-FORTIFICATION-CONSUMER`、`X-B-4-D209-RELEASE-DATA` 阻断。未越权修改 A 独占文件或冻结共享契约。

## B5 final GO — 2026-08-26

B5 is complete and releasable. D-210–D-214 are implemented, cross-seam release gate is GO (8/8), full backend is 1202 pass / 0 fail / 3 dependency skips, and deterministic court/world 50-turn probes pass. See `B5_SNAPSHOT_STATUS.md` and `docs/B5_VALIDATION_20260826.md`.

## 第二步最终增补 D-215…D-219 — 2026-08-26

本节覆盖并取代上方 B5 final GO 的旧测量值；历史 NO-GO 与 D-210…D-214 记录保留为审计轨迹。

### 逐章关闭结果

| 冻结章节 | 关闭内容 | 结果 |
|---|---|---|
| D-215 | 四类终局朝愿判定、中立 DTO、快照、计分元数据、纪要/API/前端 | 完成 |
| D-216 | 命令式封锁、route-bound 标记、T+1 消费、失效事件、自动复航 | 完成 |
| D-217 | 建设与科研精确 T−1 拨付新鲜度 | 完成 |
| D-218 | 八个修正消费点结构化夹取事件、可见性、当回合有界保留 | 完成 |
| D-219 | 接受后的 typed promise 开账、机械履约、一次性毁约后果 | 完成 |

详见 `docs/B5_D215_D219_REQUIREMENTS.md` 的逐条“规范—文件—测试”矩阵。

### 最终实测

- 独立发行门禁：**GO，13/13 PASS**（包含 D-215…D-219）。
- 完整后端：**1217 pass / 0 fail / 3 dependency skips**。
- 前端可执行回归：**90 pass / 0 fail**；全 `src` TypeScript 7 源码兼容检查 PASS。
- `compileall`、22 个 YAML、默认世界镜像、提示词余量、同种子重放：全部 PASS。
- B5 50 回合：八国各 11 门、全部 `era_4`；快照 `176514 → 208764`，比 `1.182705`。
- World 50 回合：canonical SHA-256 `153451e257714dba8fdc066a9899081c0aacacd23ecea8e3ecc3cee677c88e25`；快照比 `1.091913`。

---

## 新世界两级版本开关 · 完整第二步默认开启（2026-08-26）

### 产品行为

- “生成新世界”新增两个可访问的开关：**第一步 · 五席朝廷**、**第二步 · 完整文明层**。
- 新世界默认两步全开，默认回合上限调整为 50；第二步显式使用 `ruleset_id="classical"`。
- 关闭第一步会立即关闭并禁用第二步；前端场景材料化、建局 HTTP 覆盖、后端 JSON/YAML 场景加载三层均执行同一依赖约束。
- 三个有效模式：
  1. 全关：`court_enabled=false`、`ruleset_id=""`；
  2. 仅第一步：`court_enabled=true`、`ruleset_id=""`；
  3. 两步全开：`court_enabled=true`、`ruleset_id="classical"`。
- 固定六边形前端预设与自定义世界共用开关；服务端 YAML 实验模板继续以 YAML 显式字段为准。

### 第二步全能力

第二开关开启后，人口、建设、科技与时代、贸易与封锁、地格价值、国策、朝愿、历史账以及 D-210～D-219 全路径均进入正式规则包，不再因建局请求漏传 `ruleset_id` 静默回退。

### 最终验证

- 后端完整回归：**1219 pass / 0 fail / 3 dependency skips**；
- 前端完整离线回归：**95 pass / 0 fail**；开关新增回归覆盖默认值、依赖归一化、三个有效模式、预设降级与 HTTP 请求体；
- 核心 TypeScript 严格检查：PASS；`WorldSetup.tsx` TSX 转译/导入：PASS；
- 第二步跨层发行门禁：**GO，13/13 PASS**；
- 前端生成 → 后端加载 smoke：`court_enabled=true`、`ruleset_id=classical`、3 国/3 朝廷、57 格、3 科技状态、3 国策状态（每国四轴）；
- `compileall`、默认世界镜像与 10 个产品 YAML：PASS；
- 视觉 QA：1440×900 桌面、390px 移动端、第二步禁用态均无横向溢出、覆盖或裁切，开关层级与禁用关系清晰。

实现与操作口径见 `docs/V2_WORLD_GENERATION_SWITCHES.md`。

---

## 提示词乱码彻底修复与第二步专项审计（2026-08-26）

- 根因：`seat_prompt_renderer._readback_lines()` 的标题被保存为 `\uFFFD\uFFFD\uFFFD上一回合】`；已恢复为 `【上一回合】`。原 AI 请求日志的 324 个 U+FFFD 全部分布在 108 行该标题中。
- 全仓清理：U+FFFD 从 58 降至 0；严格 UTF-8、C0/C1 控制字符与 BOM 提示词源检查通过。
- 运行时防线：四臣、君主渲染出口与最终模型网关均在发送前检查；发现不可恢复乱码时阻止网络请求并记 `PROMPT_ENCODING_ERROR`。
- 第二步提示词：`classical` 下四臣、君主、`COURT_MEMOS`、内政 13 行协议及 `BUDGET_REQUEST` / `PROPOSED_WORKS` / `RESEARCH_FOCUS` 均实渲通过。
- 专项审计：29 个生产文件、12 份实际渲染提示词，替代字符 0。
- 完整回归：后端 **1225 pass / 0 fail / 3 skip**；前端 **95 pass / 0 fail**；发行门禁 **GO，13/13 PASS**。

详见 `docs/PROMPT_ENCODING_FIX_20260826.md`。



---

## D-220 真实运行全量审计与直接修复（2026-08-26）

- 审计 150 份真实模型输入/输出：结构 150/150，U+FFFD、mojibake 与非法控制字符均为 0。
- 修复决策副本未镜像完整文明 UPKEEP：人口、税收、贸易、建设、科技、时代、国策与历史账从首回合起按权威顺序生效。
- 增加首回合科技/国策预建账及无副作用朝廷 UPKEEP 预览，避免修正项与账目衰减缓冲污染。
- 修复建设死路径：内政获得设施 ID/译名/成本/工期菜单；在建项目占位并显示进度。
- 补齐财政/外务商路状态投影，同时保持军务/内政信息边界与兼容模式旧提示词。
- 清理历史误字并保持全仓实际 U+FFFD 为 0。
- 最终回归：后端 **1229/0/3**，前端 **95/0**，发行门禁 **GO 13/13**，编码审计与 compileall 均 PASS。

详见 `docs/RUNTIME_AUDIT_D220_20260826.md`。


---

## D-223…D-225 数值压力预设世界（2026-08-26）

- 新增通用 `initial_wars` / `initial_fronts` 场景字段，旧场景缺省为空；加载器拒绝悬空战争、前线、国家与地区引用。
- 新增 `numeric_stress_world`：4 国、16 地区、30 回合、3 条贸易路线、1 场预置战争、1 条前线和两条合法第三方封锁目标。
- 四国采用人口、粮食、财政、稳定、动员和人格梯度；压力局幕僚建言要求实际比较建设、科研、贸易、封锁与正面战争。
- 创建世界页增加一键入口；YAML 同时保存在根场景目录和后端镜像。
- 新增 `scripts/numeric_stress_probe.py`，零 LLM 检查调用预算、商路、封锁目标、初始战争和设施价格。
- 验证：后端 **1233 pass / 0 fail / 3 dependency skips**；前端 **96 pass / 0 fail**；发行门禁 **GO 13/13**；提示词编码审计 PASS。
- 使用与观察窗口见 `docs/NUMERIC_STRESS_PRESET.md`。

---

## D-228…D-230 数值压力长局运行修复（2026-08-27）

- 审计真实 T1–T15：300 个逻辑席位位置、277 份模型回复；缺失 23 份均为君主在发送前触发 `PROMPT_BUDGET_EXCEEDED`。另有 16 次由程序误宣告不可负担 `FORTIFY` 导致的资源修复。
- 按发行方指示，撤除本轮新增的提示压缩函数、字段及排版路径。AST 审计证明当前 `prompt_builder.py` 与 D-225 的提示字符串常量完全一致；`LEGAL_ACTIONS` 与 `COURT_MEMOS` 均逐字保留原排版和全文。
- 君主总硬预算直接由 6000 提到 10000，并对真正组装发送的单消息核算。常规 smoke 为 4791/10000，余量 5209。
- 首次只提高总预算的复验暴露第二层缺陷：合法长字段奏报为 2267–2413 tokens，会越过旧 `COURT_MEMOS=2200` 分段墙，使 120/120 君主仍降级；原 `LEGAL_ACTIONS=1500` 在真实日志也已到 1326。两个动态逐字段现直接服从 10000 总墙，不再独立拒绝完整正文。
- `FORTIFY` 的成本与可负担性继续由地区层、格层提示和判官合法值共享；刚好够钱保留，差 1 金币不宣告，显式提交仍报 `INSUFFICIENT_RESOURCES`。
- 诊断降级命令只归君主/旧单领袖所有；原 131 条展示严格重分为 23 个提示失败、16 个资源修复、92 条被错误牵连的成功大臣记录，没有第四类问题。
- 4 国 × 30 回合长字段双跑：每跑 31 快照、600 席位记录、600 次传输、0 问题调用；原始合法动作排版与完整四席叙述均为 120/120；最大实际君主提示 6640/10000；终局摘要双跑一致。
- 最终验证：后端 `1240/0/3`；前端 Node/tsx `96/0`；B5 门禁 `GO 13/13`；提示编码审计 PASS。当前环境因缺 `@types/node` 未完成正式前端 typecheck，本轮无前端源码改动。
- 详见 `docs/NUMERIC_STRESS_RUNTIME_FULL_PROMPT_10000_20260827.md`。

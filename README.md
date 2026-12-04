# WarAgent · 多厂商大模型五席朝廷战略生态沙盘

> 🌐 **在线项目展示页（60 秒交互演示）**：https://a747336684.github.io/waragent/  
> 📝 **深度复盘文档（架构取舍 / 14 局实证 / 封存蓝图）**：[docs/deep-dive.md](./docs/deep-dive.md)  
> 🔍 **CTO 脱敏实跑样本（真实朝议轨迹与人格 A/B 对照）**：[samples/](./samples/README.md)

受 **斯坦福小镇（Stanford Generative Agents）** 启发而构建的多厂商大模型战略模拟沙盘：支持从 26 款可选模型池按世界随机种子给各国发牌，让不同模型家族与 248 名内置君臣性格角色在同一片六角格大陆博弈。  
**AI 只输出 `<MEMO>` / `<DECISION>` 纯文本意图，所有战争伤亡、经济收支、人口建设与领土归属 100% 由确定性引擎单事务裁决。**

> 📌 **阶段性封存说明**：本项目在跑通 `v2.0` 六角格战争、五席三波朝议与古典文明底座（Step 2 实机调优）后主动暂停封存；规划中的 Step 3（三层战争迷雾、国内派系政变与四轴差异化赢法）保留在 [docs/deep-dive.md](./docs/deep-dive.md) 的剩余蓝图中。

![WarAgent 军情室战略观察台实机运行界面](./docs/assets/waragent-observatory-battle.png)

---

## 核心架构与实测表现

- **五席视野裁剪 × 三波串行朝议（`backend/app/engine/court_decision_service.py`）**：将单国每回合决策拆分为 **财政 ‖ 内政（第一波划线）→ 军务 ‖ 外务（第二波直面红线请事）→ 君主（第三波全盘裁断）**，避免自由群聊失控，让部门本位冲突自然长出来。
- **“墙与线”双轨判官 + 阳奉阴违（`action_validator.py` / `insubordination.py`）**：引擎硬规则（合法目标/邻接/资源）构成不可逾越的“墙”；财政/内政建议限额是可被君主强推突破的“线”（照常执行但在朝议账本记账付代价）。高急迫奏报屡遭驳回且信任跌穿阈值时，触发确定性阳奉阴违偏移或换相代谢。
- **跨厂商通用文本契约（`memo_prompt_contract.py` / `repair.py`）**：不绑定单一厂商私有 Function Calling / JSON Mode，提示端与解析端共用单一机器字段表；发送前执行 `U+FFFD` 乱码熔断；单席故障独立记为 `SICK（称病）` 回退真实存量，绝不拖垮朝议。
- **古典文明与六角格战棋底座（`scenarios/rulesets/classical/` + `engine/`）**：Macro `Region` 管战略经济、Micro `HexCell` 管逐格战斗/前线/断补惩罚，叠加人口、基建、科技、商路封锁（`BLOCKADE`）、四轴对称国策与恩怨历史账。
- **实测与回归数据**：
  - **实机跑局**：本地 14 局实跑共 **2,193 次 `gpt-5.4` 调用总完成率 `98.54%`**；终版 4 国 35 回合达到 **`700 / 700`（100%）一次通过、0 修复、0 降级**；
  - **人格 A/B 实验**：同种子仅换 `Asteria` 财政大臣人格，次年预算上限拉开 **`+63.6%`（220 vs 360 金）** 并联动改写君主征兵裁断；
  - **工程回归**：后端内置运行器 **`1,240 pass / 0 fail`**（3 skip 缺可选依赖）、前端 **`96 pass / 0 fail`**、第二步跨层发行门禁 **`13 / 13 GO`**。

---

## 快速启动与零费用离线复现

### 1. 本地启动前后端观察台（Windows 一键脚本）

```powershell
Copy-Item .env.example .env
# 在 .env 中填入你的 OpenAI 兼容接口地址 LLM_BASE_URL 与 LLM_API_KEY
powershell -ExecutionPolicy Bypass -File .\start.ps1
# 浏览器自动打开 http://127.0.0.1:5180（后端监听 127.0.0.1:8010）
```

> 或手动分别启动：`cd backend && pip install -e .. && uvicorn app.main:app --port 8010`，以及 `cd frontend && npm install && npm run dev`。

### 2. 离线自动化回归与确定性双跑复验（无 API 费用）

```bash
# 1. 后端全量测试（仓库内置零依赖运行器，无需额外装 pytest）
python backend/tools/run_tests.py

# 2. 第二步跨层发行门禁（13/13 GO）与提示词编码审计
python scripts/court_b5_release_gate.py
python backend/tools/audit_prompt_encoding.py

# 3. 4 国 × 30 回合 600 席位完整管线双跑确定性校验（内存替身，无外网调用）
python scripts/numeric_stress_runtime_probe.py --runs 2

# 4. 前端离线纯逻辑与契约单测（Node 内置测试运行器）
cd frontend && npm test
```

---

## 目录结构

```text
├── backend/
│   ├── app/
│   │   ├── api/            # HTTP 端点、SSE 实时流、服务端视角裁剪与投影
│   │   ├── domain/         # 领域模型、枚举、命令与领域事件（无 I/O）
│   │   ├── engine/         # 11 阶段单事务确定性引擎、三波朝议调度、阳奉阴违与人事
│   │   ├── agents/         # 通用纯文本契约、五席渲染、16 错码判官与低温修复
│   │   └── persistence/    # SQLite WAL 事务、仓储与回合快照
│   ├── tests/              # 后端单元 / 集成 / 50 回合压力测试集（1,240+ 用例）
│   └── tools/              # 零依赖测试运行器、提示词 smoke 与 UTF-8 审计脚本
├── frontend/src/           # React + TypeScript 六角格军情室观察台与朝议纪要面板
├── scenarios/
│   ├── default_world.yaml  # 8 国 24 区经典布局（含 248 人朝廷人格种子）
│   ├── numeric_stress_world.yaml
│   └── rulesets/classical/ # 第二版古典文明定价常量（人口/基建/科技/国策/历史账）
├── scripts/                # 跨层发行门禁（court_b5_release_gate.py）与长局探针
├── docs/                   # GitHub Pages 展示页 (index.html + assets/)、深度复盘 (deep-dive.md) 与设计审计文档
└── samples/                # 14 局实机库脱敏导出样本（JSON）
```

---

## 阶段性封存边界（坦诚说明）

1. **实机科技解锁断层**：`backend/app/agents/memo_validator.py:705` 对科技 ID 调用大写转换后与小写规则集合比对，导致真实对局中 `RESEARCH_FOCUS` 被静默归零（离线合成探针绕过文本解析入口未捕获该断层）；
2. **Step 3 核心机制未施工**：《v2.0 大版本升级方案》中的三层“所信世界”战争迷雾、付费侦查、国内派系情绪驱动政变及四轴差异化赢法均保留在规划阶段；
3. **长局时延特性**：五席三波串行模式下实机单次调用中位耗时约 `22.5s`（P95 `42.6s`），定位为慢节奏观战与自动推演实验沙盘。

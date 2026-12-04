# B5 第二步最终验证 — 2026-08-26

> **历史快照：** 本页冻结 D-210…D-219 的 6000-token 发行数据；D-230 已将君主硬预算提高到 10000，见 `NUMERIC_STRESS_RUNTIME_FULL_PROMPT_10000_20260827.md`。

## 结论

**GO** — D-210…D-219、跨层接缝、回归、探针、快照与发行清单全部通过。

## 实测结果

| 验证 | 结果 |
|---|---|
| 独立跨层发行门禁 | GO；13 PASS；0 blocker |
| 完整后端最小运行器 | 1217 pass / 0 fail / 3 skip |
| D-215 / D-218 专项 | 3 / 0 / 0 |
| D-216 closeout | 18 / 0 / 0 |
| D-217 final-contract + construction | 13 + 20，均 0 fail |
| D-219 diplomacy | 22 / 0 / 0 |
| Python compileall | PASS |
| YAML 解析 | PASS，22 文件 |
| 默认世界镜像 | PASS；`6d9e2fdda8f5156f20c130b4c32c10fa5cd7e17361c441a620545bee3c41848a`；118600 bytes |
| 提示词 smoke | PASS；MONARCH 4788/6000；CIV_HEADROOM 1212 |
| 前端 Node/tsx 可执行集 | 90 pass / 0 fail |
| 全前端 `src` TS7 兼容检查 | PASS（临时 ambient 仅替代缺失的外部类型包） |
| Court 50 回合探针 | PASS；每国 11 门；全为 era_4；快照比 1.182705 |
| World 50 回合探针 | PASS；canonical SHA-256 `153451e257714dba8fdc066a9899081c0aacacd23ecea8e3ecc3cee677c88e25`；快照比 1.091913 |
| 同种子独立重放 | 两条探针输出逐字节一致 |

## D-218 快照护栏说明

冻结契约要求“每次夹取都产事件”，并以“只保留当前回合、进入新回合清上一回合”实现有界；未给数值条数上限。当前回合事件载荷把 Court 探针从 `176514` 增至 `208764` bytes（`1.182705×`）。因此 `scripts/civ_b5_probe.py` 的历史积累护栏调整为 `<1.25`：仍能阻止跨回合无限累积，但不会违反契约丢弃合法的本回合事件。World 探针同理为 `176504 → 192727`（`1.091913×`）。

## 前端环境说明

沙箱最初没有项目本地 `node_modules`、锁文件、Vite、Vitest 或完整 React 类型包，且联网安装不可用。验收没有把这种限制伪装成 build PASS：

- 使用 Node 24 + 离线 `tsx` 跑完 90 条实际测试；
- 使用离线 TypeScript 7 与临时 ambient 外部模块声明检查全部 `frontend/src`；
- 修复检查发现的真实 `BattleMarker.sequence` / `BattleDetail.sequence` 缺口和未用导入；
- 未运行依赖完整 Vite/Vitest/Playwright 安装的正式 bundle/browser 套件，发行包也不夹带临时依赖。

## 有意跳过

后端 3 个模块由依赖门控：FastAPI health、Hypothesis smoke、FastAPI pause-gate。它们明确计作 skip，不计作 pass。

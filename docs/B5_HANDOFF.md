# B5 / 第二步最终交接

**状态：GO。** 本包完成 D-210…D-219；历史 continuation NO-GO 仅作前态证据，不再是当前结论。

## 从这里开始

1. `B5_SNAPSHOT_STATUS.md`
2. `docs/B5_D215_D219_REQUIREMENTS.md`
3. `docs/B5_RELEASE_GATE.md` / `.json`
4. `docs/B5_VALIDATION_20260826.md`
5. `docs/B5_COURT_PROBE.md` 与 `docs/B5_WORLD_PROBE.md`
6. `SHA256SUMS.txt`

## 最终增补

- D-215：终局朝愿中立结果贯通快照、计分元数据、API、纪要与前端。
- D-216：封锁改为 COMBAT 命令产生、下一次 UPKEEP 精确消费并重检。
- D-217：建设与科研只认精确 T−1 拨付。
- D-218：全部修正消费点产当前回合结构化夹取审计事件。
- D-219：只从已接受的结构化承诺条款开账并机械履约。

## 复现

```bash
export PYTHONPATH="$PWD:$PWD/backend"
python3 backend/tools/run_tests.py
python3 scripts/court_b5_release_gate.py --json docs/B5_RELEASE_GATE.json --markdown docs/B5_RELEASE_GATE.md
python3 scripts/civ_b5_probe.py --turns 50 --seed 20250206
python3 scripts/civ_probe.py --turns 50 --seed 20250206
python3 -m compileall -q backend/app backend/tests scripts
python3 scripts/gen_default_world.py --check
python3 backend/tools/smoke_seat_prompt.py
cd frontend && node --import tsx --test tests/unit/pureLogic.test.ts tests/unit/courtCivScaffold.test.ts tests/e2e/court-minutes.fixture.test.ts
```

前端正常开发环境还可运行 `npm run typecheck`、`npm test` 与 `npm run build`；本沙箱无完整 Vite/Vitest 依赖且禁止联网，故使用 Node/tsx 可执行集与临时 TypeScript 兼容检查，未把依赖目录打入发行包。

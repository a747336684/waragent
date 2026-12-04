#!/usr/bin/env bash
# WarAgent CI 入口：lint + test。任一步失败即退出。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "[ci] scenarios :: generated default-world mirror"
python3 scripts/gen_default_world.py --check

echo "[ci] backend :: ruff check"
ruff check backend

echo "[ci] backend :: pytest"
pytest

echo "[ci] frontend :: typecheck"
(cd frontend && npm run typecheck)

echo "[ci] frontend :: vitest"
(cd frontend && npm test -- --run)

echo "[ci] all green"

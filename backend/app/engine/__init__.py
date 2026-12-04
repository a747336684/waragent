"""Engine 层导出：回合调度、错误、UPKEEP 经济。

契约：本包不得 import fastapi / sqlalchemy / requests / httpx；仅依赖 domain / persistence / scenarios。
"""
from app.engine.errors import (
    EngineError,
    TurnAlreadyRunning,
    TurnConflict,
    TurnTransactionError,
)
from app.engine import combat, diplomacy, mobilization, occupation, politics, peace
from app.engine.turn_orchestrator import TurnOrchestrator, TurnResult

__all__ = [
    "EngineError",
    "TurnAlreadyRunning",
    "TurnConflict",
    "TurnTransactionError",
    "TurnOrchestrator",
    "TurnResult",
    "diplomacy",
    "mobilization",
    "combat",
    "occupation",
    "politics",
    "peace",
]

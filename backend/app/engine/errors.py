"""引擎层领域异常（契约 3.3.2：TurnOrchestrator.advance）。"""
from __future__ import annotations


class EngineError(Exception):
    """所有引擎领域异常的基类（便于 API 层统一捕获）。"""


class TurnConflict(EngineError):
    """expected_turn 与实际 current_turn 不匹配（对应 HTTP 409）。"""

    def __init__(self, expected: int, actual: int):
        super().__init__(
            f"expected_turn={expected} does not match current_turn={actual}"
        )
        self.expected = expected
        self.actual = actual


class TurnAlreadyRunning(EngineError):
    """同一模拟已有回合在推进中（对应 HTTP 423）。"""

    def __init__(self, sim_id: str):
        super().__init__(f"simulation {sim_id!r} already advancing")
        self.sim_id = sim_id


class TurnTransactionError(EngineError):
    """回合事务不可恢复失败（对应 HTTP 500 + 写 simulation.failed）。"""

    def __init__(self, reason: str, cause: BaseException | None = None):
        super().__init__(reason)
        self.reason = reason
        self.cause = cause

"""Agent 层异常定义（施工步骤 4）。"""
from __future__ import annotations


class LlmError(Exception):
    pass


class LlmTimeout(LlmError):
    pass


class LlmTransportError(LlmError):
    pass


class LlmConfigError(LlmError):
    pass


class PromptEncodingError(LlmError):
    """提示词含不可恢复的乱码标记，必须在发往模型前中止。"""

    def __init__(self, label: str, issues: tuple[str, ...]):
        self.label = label
        self.issues = tuple(issues)
        detail = "; ".join(self.issues)
        super().__init__(f"{label} contains invalid text encoding markers: {detail}")


class PromptBudgetExceeded(Exception):
    def __init__(
        self,
        total_tokens: int,
        budget: int,
        per_section: dict,
        over_sections: dict | None = None,
    ):
        self.total_tokens = total_tokens
        self.budget = budget
        self.per_section = dict(per_section)
        self.over_sections = dict(over_sections or {})
        if self.over_sections:
            # 旧文案固定报“total > budget”，但分段超限时总数往往远低于总预算
            # （如 1777 > 6000），完全误导排查方向，故改为直接点名超限分段。
            detail = "；".join(f"{k}={v}" for k, v in sorted(self.over_sections.items()))
            super().__init__(
                f"prompt over budget: 不可裁剪分段超出分段预算 [{detail}]"
                f"（总计 {total_tokens}/{budget}）; per_section={per_section}"
            )
        else:
            super().__init__(
                f"prompt over budget after trim: {total_tokens} > {budget}; per_section={per_section}"
            )


class MissingBeliefState(Exception):
    pass


class ContractViolation(Exception):
    pass

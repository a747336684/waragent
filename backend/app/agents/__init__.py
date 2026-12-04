"""Agent 层（施工步骤 5）。

本包包含 LLM 网关、状态编译器、提示构造、长期记忆，
以及解析器/验证器/修复（M1 Package D）。叙事属后续步骤。
"""
from app.agents.action_validator import (
    ATTACK_ACTIONS,
    COMMITMENT_RANGES,
    FRONT_ACTIONS,
    MAX_ASSESSMENT_CHARS,
    MAX_PUBLIC_MESSAGE_CHARS,
    NO_TARGET_ACTIONS,
    REGION_SELF_ACTIONS,
    ValidationCode,
    ValidationContext,
    ValidationFailure,
    hold_downgrade,
    validate,
)
from app.agents.errors import (
    ContractViolation,
    LlmConfigError,
    LlmError,
    LlmTimeout,
    LlmTransportError,
    MissingBeliefState,
    PromptBudgetExceeded,
)
from app.agents.llm_gateway import (
    LLM_ROLE_LEADER,
    LLM_ROLE_NARRATOR,
    LLM_ROLE_REPAIR,
    LlmConfig,
    LlmGateway,
    LlmResult,
    mask_headers,
)
from app.agents.memories import (
    DECISION_MEMORY_BUDGET,
    DECISION_MEMORY_TOP_K,
    MAX_MEMORY_PER_COUNTRY,
    MemoryEntry,
    MemoryStore,
)
from app.agents.prompt_builder import (
    SECTION_BUDGETS,
    TOTAL_BUDGET,
    TRIM_PRIORITY,
    RenderedPrompt,
    render_prompt,
)
from app.agents.repair import (
    REPAIR_PROMPT_TEMPLATES,
    REPAIR_SYSTEM_PROMPT,
    DecisionOutcome,
    build_repair_prompt,
    finalize_country_decision,
)
from app.agents.response_parser import (
    DiplomaticIntent,
    NoDecisionBlock,
    ParsedDecision,
    parse,
)
from app.agents.state_compiler import (
    DecisionPackage,
    LegalActionSet,
    RelationLine,
    WarBlock,
    build_legal_actions,
    compile_decision_package,
)
from app.agents.tokens import estimate_tokens

__all__ = [
    "ATTACK_ACTIONS",
    "COMMITMENT_RANGES",
    "ContractViolation",
    "DECISION_MEMORY_BUDGET",
    "DECISION_MEMORY_TOP_K",
    "DecisionOutcome",
    "DecisionPackage",
    "DiplomaticIntent",
    "FRONT_ACTIONS",
    "LLM_ROLE_LEADER",
    "LLM_ROLE_NARRATOR",
    "LLM_ROLE_REPAIR",
    "LegalActionSet",
    "LlmConfig",
    "LlmConfigError",
    "LlmError",
    "LlmGateway",
    "LlmResult",
    "LlmTimeout",
    "LlmTransportError",
    "MAX_ASSESSMENT_CHARS",
    "MAX_MEMORY_PER_COUNTRY",
    "MAX_PUBLIC_MESSAGE_CHARS",
    "MemoryEntry",
    "MemoryStore",
    "MissingBeliefState",
    "NO_TARGET_ACTIONS",
    "NoDecisionBlock",
    "ParsedDecision",
    "PromptBudgetExceeded",
    "REGION_SELF_ACTIONS",
    "REPAIR_PROMPT_TEMPLATES",
    "REPAIR_SYSTEM_PROMPT",
    "RelationLine",
    "RenderedPrompt",
    "SECTION_BUDGETS",
    "TOTAL_BUDGET",
    "TRIM_PRIORITY",
    "ValidationCode",
    "ValidationContext",
    "ValidationFailure",
    "WarBlock",
    "build_legal_actions",
    "build_repair_prompt",
    "compile_decision_package",
    "estimate_tokens",
    "finalize_country_decision",
    "hold_downgrade",
    "mask_headers",
    "parse",
    "render_prompt",
    "validate",
]

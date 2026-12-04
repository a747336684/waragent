"""建局规则包覆盖的纯函数（X-A-5）。

本模块刻意不依赖 FastAPI 或数据库，使 ``None`` / 空串 / 非空 ID 的优先级能在
最小测试运行器里逐位验证。读档不经过这里；读档仍只认快照中的 ``ruleset_id``。
"""
from __future__ import annotations

from typing import Any, Callable

from app.domain.ruleset import RulesetError, load_ruleset_by_id


def apply_requested_ruleset(
    scenario: Any,
    requested_ruleset_id: str | None,
    *,
    loader: Callable[[str], object] = load_ruleset_by_id,
):
    """按冻结优先级把请求覆盖到场景。

    * ``None``：不覆盖，原对象原样返回；
    * ``""``：显式关闭文明层，不调用规则包加载器；
    * 非空：先验证能加载，再复制场景并覆盖。
    """
    if requested_ruleset_id is None:
        return scenario
    if requested_ruleset_id:
        if not bool(getattr(scenario, "court_enabled", False)):
            raise RulesetError([
                f"ruleset {requested_ruleset_id!r} requires court_enabled=true; "
                "v2 step 2 cannot run without v2 step 1"
            ])
        loader(requested_ruleset_id)
    return scenario.model_copy(update={"ruleset_id": requested_ruleset_id})


__all__ = ["apply_requested_ruleset"]

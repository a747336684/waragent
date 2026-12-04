"""Belief state 与 IntelEstimate 生成（施工步骤 4 / §11.25）。

职责：
- 根据真值与观察来源构造 IntelEstimate（OWN / PUBLIC / BORDER / RECON / SECRET_MESSAGE / BATTLE）。
- 本步仅实现确定性初始化：OWN=1.00，PUBLIC=0.60，BORDER=0.50，RECON=0.85，SECRET_MESSAGE=0.65，BATTLE=0.80。
- 未引入随机；后续步骤可在同一接口上叠加行为。
不属于 belief state 的任何内容（完整真值）不得从这里返回到上层。
"""
from __future__ import annotations

from app.domain.enums import IntelSource
from app.domain.models import IntelEstimate

_SOURCE_CONFIDENCE = {
    IntelSource.OWN: 1.00,
    IntelSource.PUBLIC: 0.60,
    IntelSource.BORDER: 0.50,
    IntelSource.RECON: 0.85,
    IntelSource.SECRET_MESSAGE: 0.65,
    IntelSource.BATTLE: 0.80,
}


def source_confidence(src: IntelSource) -> float:
    return _SOURCE_CONFIDENCE[src]


def build_estimate(
    *,
    observer_country_id: str,
    subject_type: str,
    subject_id: str,
    metric: str,
    truth: float,
    source: IntelSource,
    observed_turn: int,
) -> IntelEstimate:
    """依据来源将真值包为 IntelEstimate；调用方需自行确保真值可见。"""
    conf = _SOURCE_CONFIDENCE[source]
    # 区间宽度与 bands.confidence_interval 对齐：以 conf 阈值确定宽度
    if conf >= 0.80:
        w = 0.10
    elif conf >= 0.60:
        w = 0.25
    elif conf >= 0.40:
        w = 0.50
    else:
        w = 1.00
    lo = max(0.0, truth * (1 - w))
    hi = truth * (1 + w)
    return IntelEstimate(
        observer_country_id=observer_country_id,
        subject_type=subject_type,
        subject_id=subject_id,
        metric=metric,
        estimated_min=lo,
        estimated_max=hi,
        confidence=conf,
        source=source,
        observed_turn=observed_turn,
    )



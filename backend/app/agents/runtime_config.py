"""运行时 LLM 配置（前端可改），覆盖 .env / 环境变量。

为什么需要它：
- 原实现只从 `.env` 读取一次（且 uvicorn 在 backend/ 下启动时根目录 .env 根本不会被读到），
  一旦兼容接口地址/key 不对，DECISION 阶段会静默降级为 HOLD —— 表现就是“点下一回合，
  没有调用 LLM 就直接跳到下一回合”。
- 现在前端可以直接设置并测试 LLM 接入，配置存在进程内（可选落盘 runtime_llm.json），
  每次推进回合都用最新配置构造 LlmGateway。
"""
from __future__ import annotations

import json
import threading
import random
from dataclasses import dataclass, asdict, field
from pathlib import Path
from datetime import datetime, timezone
from typing import Iterable, Optional

from app.agents.llm_gateway import (
    COURT_MIN_PER_COUNTRY_CONCURRENCY,
    LlmConcurrencyCoordinator,
    LlmConfig,
    LlmGateway,
)
from app.config import get_settings

_STORE_PATH = Path(__file__).resolve().parents[2] / "runtime_llm.json"
_MUTEX = threading.Lock()

# 共享限流器（§7.2）。按容量对缓存：容量未变时所有模型的网关拿到同一个实例，
# 因此全局并发不会被模型数或席位数乘大；容量改了才重建。
_COORDINATOR: Optional[LlmConcurrencyCoordinator] = None
_COORDINATOR_KEY: Optional[tuple[int, int]] = None
_COORDINATOR_MUTEX = threading.Lock()


@dataclass
class LlmRuntimeConfig:
    base_url: str
    api_key: str
    model: str
    temperature: float = 0.7
    max_tokens: int = 700
    timeout_seconds: float = 120.0
    transport_retries: int = 2
    global_concurrency: int = 4
    per_country_concurrency: int = 1
    enabled: bool = True
    # §7.2：五席朝议模式开关。为 True 时 per_country_concurrency 不得小于 2，
    # 否则同波两席被分国信号量串行化，三波屏障失去意义。旧模式仍允许 1。
    court_mode: bool = False
    # §6.5：兼容接口能力开关。默认均为 False（当前兼容服务端既不支持 system 角色，
    # 也不支持 temperature/max_tokens）；由 /llm/test 探测后回写，或由前端手动指定。
    supports_system_role: bool = False
    supports_sampling_params: bool = False
    # 各国模型分配（§6.6）。
    # - model_assignment_mode="fixed"：所有国家共用 model（旧行为，保持默认）。
    # - model_assignment_mode="random"：从 model_pool 里按模拟种子确定性随机发牌，
    #   同一 seed + 同一国家集合永远得到同一套分配，便于复现实验。
    # - country_models：手工钉死某国用哪个模型，优先级高于随机分配。
    model_pool: list[str] = field(default_factory=list)
    model_assignment_mode: str = "fixed"
    country_models: dict[str, str] = field(default_factory=dict)
    # §15.1 能力探测：最近一次 GET /models 探到的模型名。只是缓存的候选项，
    # 不参与任何结算；探不到（兼容接口未实现 /models）也不影响 chat/completions 调用。
    discovered_models: list[str] = field(default_factory=list)
    models_probed_at: Optional[str] = None

    def to_public_dict(self) -> dict:
        """返回给前端的形态：绝不回传完整 API Key。"""
        key = self.api_key or ""
        return {
            "base_url": self.base_url,
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "timeout_seconds": self.timeout_seconds,
            "transport_retries": self.transport_retries,
            "global_concurrency": self.global_concurrency,
            "per_country_concurrency": self.per_country_concurrency,
            "enabled": self.enabled,
            "court_mode": self.court_mode,
            "supports_system_role": self.supports_system_role,
            "supports_sampling_params": self.supports_sampling_params,
            "model_pool": list(self.model_pool),
            "model_assignment_mode": self.model_assignment_mode,
            "country_models": dict(self.country_models),
            "discovered_models": list(self.discovered_models),
            "models_probed_at": self.models_probed_at,
            "api_key_set": bool(key) and key != "changeme",
            "api_key_preview": (key[:4] + "***" + key[-2:]) if len(key) > 8 else "***",
        }


_current: Optional[LlmRuntimeConfig] = None


def _from_settings() -> LlmRuntimeConfig:
    s = get_settings()
    return LlmRuntimeConfig(
        base_url=str(s.llm_base_url),
        api_key=s.llm_api_key,
        model=s.llm_model_leader,
        temperature=s.llm_leader_temperature,
        timeout_seconds=s.llm_timeout_seconds,
        transport_retries=s.llm_transport_retries,
        global_concurrency=s.llm_global_concurrency,
        per_country_concurrency=s.llm_per_country_concurrency,
    )


def _load_from_disk() -> Optional[LlmRuntimeConfig]:
    if not _STORE_PATH.exists():
        return None
    try:
        raw = json.loads(_STORE_PATH.read_text(encoding="utf-8"))
        return LlmRuntimeConfig(**raw)
    except Exception:
        return None


def _save_to_disk(cfg: LlmRuntimeConfig) -> None:
    try:
        _STORE_PATH.write_text(
            json.dumps(asdict(cfg), ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass  # 落盘失败不影响进程内使用


def get_runtime_config() -> LlmRuntimeConfig:
    global _current
    with _MUTEX:
        if _current is None:
            _current = _load_from_disk() or _from_settings()
        return _current


def validate_court_concurrency(*, court_mode: bool, per_country_concurrency: int) -> None:
    """校验朝廷模式下的单国并发下限（§7.2）。

    Args:
        court_mode: 是否启用五席朝议。
        per_country_concurrency: 待校验的单国并发值。

    Raises:
        ValueError: 朝廷模式开启但单国并发低于下限。消息中含具体数值，
            供配置 API 直接回显给使用者。
    """
    if court_mode and int(per_country_concurrency) < COURT_MIN_PER_COUNTRY_CONCURRENCY:
        raise ValueError(
            "朝廷模式（court_mode=true）要求 per_country_concurrency >= "
            f"{COURT_MIN_PER_COUNTRY_CONCURRENCY}，当前为 {per_country_concurrency}；"
            "否则同波的两位大臣会被串行化。"
        )


def get_coordinator() -> LlmConcurrencyCoordinator:
    """取进程级共享限流器，容量取自当前运行时配置。

    Returns:
        LlmConcurrencyCoordinator: 容量未变时返回同一实例，因此不同模型、
        不同席位的网关共享同一份全局名额。
    """
    global _COORDINATOR, _COORDINATOR_KEY
    cfg = get_runtime_config()
    key = (int(cfg.global_concurrency), int(cfg.per_country_concurrency))
    with _COORDINATOR_MUTEX:
        if _COORDINATOR is None or _COORDINATOR_KEY != key:
            _COORDINATOR = LlmConcurrencyCoordinator(
                global_concurrency=key[0], per_country_concurrency=key[1]
            )
            _COORDINATOR_KEY = key
        return _COORDINATOR


def update_runtime_config(patch: dict) -> LlmRuntimeConfig:
    """部分更新运行时配置。api_key 为空字符串/None 时保留原值。

    Args:
        patch: 字段名 -> 新值。值为 ``None`` 或字段不存在时跳过。

    Returns:
        LlmRuntimeConfig: 合并后的新配置（已落盘）。

    Raises:
        ValueError: 合并后违反 §7.2 的朝廷并发下限。此时**不会**写入任何变更。
    """
    global _current
    with _MUTEX:
        cur = _current or _load_from_disk() or _from_settings()
        data = asdict(cur)
        for k, v in patch.items():
            if k not in data or v is None:
                continue
            if k == "api_key" and str(v).strip() == "":
                continue
            data[k] = v
        if isinstance(data.get("base_url"), str):
            data["base_url"] = data["base_url"].strip()
        # 先校验再落盘：非法组合不得留下半份配置。
        validate_court_concurrency(
            court_mode=bool(data.get("court_mode", False)),
            per_country_concurrency=int(data.get("per_country_concurrency", 1)),
        )
        _current = LlmRuntimeConfig(**data)
        _save_to_disk(_current)
        return _current


def build_gateway(model: Optional[str] = None) -> Optional[LlmGateway]:
    """按当前运行时配置构造网关；enabled=False 时返回 None（确定论降级）。

    ``model`` 非空时覆盖全局模型名，供“各国随机分配模型”逐国构造网关。
    """
    cfg = get_runtime_config()
    if not cfg.enabled:
        return None
    return LlmGateway(
        LlmConfig(
            base_url=cfg.base_url,
            api_key=cfg.api_key,
            model=(model or cfg.model),
            temperature=cfg.temperature,
            max_tokens=cfg.max_tokens,
            timeout_seconds=cfg.timeout_seconds,
            transport_retries=cfg.transport_retries,
            supports_system_role=cfg.supports_system_role,
            supports_sampling_params=cfg.supports_sampling_params,
        ),
        coordinator=get_coordinator(),
    )


def assign_country_models(
    country_ids: Iterable[str],
    *,
    seed: Optional[int] = None,
    pool: Optional[list[str]] = None,
    mode: Optional[str] = None,
) -> dict[str, str]:
    """为每个国家确定本局使用的模型名。

    优先级：country_models 手工钉选 > 随机发牌 > 全局 model。

    随机模式采用“轮转铺满 + 洗牌”而不是逐国独立抽样，保证任意两个模型的
    使用国数相差不超过 1，避免小样本下“8 国里 7 国抽到同一个模型”使对比实验失效。
    给定相同 seed 与相同国家集合时结果完全可复现。
    """
    cfg = get_runtime_config()
    ids = sorted({str(c) for c in country_ids if str(c).strip()})
    if not ids:
        return {}

    use_mode = (mode or cfg.model_assignment_mode or "fixed").strip().lower()
    raw_pool = cfg.model_pool if pool is None else pool
    candidates = [str(m).strip() for m in (raw_pool or []) if str(m).strip()]

    if use_mode == "random" and candidates:
        rng = random.Random(seed if seed is not None else 0)
        deck = [candidates[i % len(candidates)] for i in range(len(ids))]
        rng.shuffle(deck)
        out = {cid: deck[i] for i, cid in enumerate(ids)}
    else:
        out = {cid: cfg.model for cid in ids}

    for cid, pinned in (cfg.country_models or {}).items():
        if cid in out and str(pinned or "").strip():
            out[cid] = str(pinned).strip()
    return out


def build_country_gateways(
    country_ids: Iterable[str], *, seed: Optional[int] = None
) -> dict[str, LlmGateway]:
    """按模型分配逐国构造网关；enabled=False 时返回空字典。

    相同模型的国家共用同一个网关实例，以保留并发信号量的限流语义。
    """
    assignment = assign_country_models(country_ids, seed=seed)
    by_model: dict[str, LlmGateway] = {}
    out: dict[str, LlmGateway] = {}
    for cid, model in assignment.items():
        gw = by_model.get(model)
        if gw is None:
            gw = build_gateway(model=model)
            if gw is None:
                return {}
            by_model[model] = gw
        out[cid] = gw
    return out


def _probe_gateway(
    cfg: LlmRuntimeConfig, *, supports_system_role: bool, supports_sampling_params: bool
) -> LlmGateway:
    return LlmGateway(
        LlmConfig(
            base_url=cfg.base_url,
            api_key=cfg.api_key,
            model=cfg.model,
            temperature=0.0,
            max_tokens=16,
            timeout_seconds=min(cfg.timeout_seconds, 30.0),
            transport_retries=0,
            supports_system_role=supports_system_role,
            supports_sampling_params=supports_sampling_params,
        )
    )


def probe_models() -> dict:
    """探测兼容接口的 GET /models，返回可选模型列表（§15.1）。

    硬规则：探测失败**不抛异常、不阻断任何流程**。不少 OpenAI 兼容兼容接口只实现
    chat/completions，/models 直接 404；这时只是拿不到下拉候选，手填模型名照样能跑，
    因此失败信息以提示形式如实回报给前端，而不是报错页。
    成功时把结果缓存进运行时配置，供初始化页面下次打开直接渲染。
    """
    cfg = get_runtime_config()
    gateway = _probe_gateway(
        cfg, supports_system_role=False, supports_sampling_params=False
    )
    try:
        models = gateway.selfcheck_models()
    except Exception as exc:  # noqa: BLE001 — 探测结果要如实回报给前端
        return {
            "ok": False,
            "models": list(cfg.discovered_models),
            "count": len(cfg.discovered_models),
            "base_url": cfg.base_url,
            "error_type": type(exc).__name__,
            "error": str(exc)[:400],
            "hint": "该服务端未提供 GET /models，直接手填模型名即可，不影响对话调用。",
            "cached": bool(cfg.discovered_models),
        }

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    update_runtime_config({"discovered_models": models, "models_probed_at": stamp})
    return {
        "ok": True,
        "models": models,
        "count": len(models),
        "base_url": cfg.base_url,
        "probed_at": stamp,
        "error": None,
        "hint": (
            ""
            if models
            else "/models 可访问但返回了空列表，请手填模型名。"
        ),
        "cached": False,
    }


def probe_llm() -> dict:
    """探测连通性与兼容接口能力（§6.5 / §15.1）。

    步骤：
    1. 先用「单条 user 消息 + 不带采样参数」的最小能力形态探一次——这是真正的基础能力，
       失败就直接如实报错。
    2. 再分别试 system 角色与采样参数；能跑通才把能力开关回写到运行时配置。
       注：system 探测只能证明「不报错」，不能证明「真的送到了模型」，因此还要求
       模型按 system 里的指令回一个口令，回不对就当作不支持。
    """
    cfg = get_runtime_config()
    baseline = _probe_gateway(
        cfg, supports_system_role=False, supports_sampling_params=False
    )
    try:
        result = baseline.call(
            role="leader",
            user="Reply with the single word OK.",
            country_id="__probe__",
        )
    except Exception as exc:  # noqa: BLE001 — 探测结果要如实回报给前端
        return {
            "ok": False,
            "error_type": type(exc).__name__,
            "error": str(exc)[:400],
            "base_url": cfg.base_url,
            "model": cfg.model,
            "transport_profile": "plain_text_single_message",
        }

    # 能力探测 1：system 角色是否真的生效。
    system_ok = False
    system_note = ""
    try:
        probe = _probe_gateway(
            cfg, supports_system_role=True, supports_sampling_params=False
        ).call(
            role="leader",
            system="Whatever the user says, reply with exactly: WARAGENT_SYSTEM_OK",
            user="hello",
            country_id="__probe__",
        )
        system_ok = "WARAGENT_SYSTEM_OK" in (probe.text or "")
        if not system_ok:
            system_note = "system 段未影响输出，视为不支持（已自动改为单消息投递）"
    except Exception as exc:  # noqa: BLE001
        system_note = f"system 角色探测失败：{type(exc).__name__}"

    # 能力探测 2：temperature / max_tokens 是否被接受。
    sampling_ok = False
    sampling_note = ""
    try:
        _probe_gateway(
            cfg, supports_system_role=False, supports_sampling_params=True
        ).call(
            role="leader",
            user="Reply with the single word OK.",
            country_id="__probe__",
            temperature=0.0,
            max_tokens=16,
        )
        sampling_ok = True
    except Exception as exc:  # noqa: BLE001
        sampling_note = f"采样参数不可用：{type(exc).__name__}（已自动省略）"

    # 能力探测 3：/models 是否可用（§15.1）。失败不影响连通性结论。
    models_result = probe_models()

    update_runtime_config(
        {
            "supports_system_role": system_ok,
            "supports_sampling_params": sampling_ok,
        }
    )

    return {
        "ok": True,
        "models": models_result.get("models") or [],
        "models_ok": bool(models_result.get("ok")),
        "models_error": models_result.get("error"),
        "base_url": cfg.base_url,
        "model": cfg.model,
        "latency_ms": result.latency_ms,
        "sample": (result.text or "")[:120],
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "supports_system_role": system_ok,
        "supports_sampling_params": sampling_ok,
        "transport_profile": (
            "system_plus_user" if system_ok else "plain_text_single_message"
        ),
        "notes": [
            x
            for x in (
                system_note,
                sampling_note,
                "" if models_result.get("ok") else str(models_result.get("hint") or ""),
            )
            if x
        ],
    }


__all__ = [
    "LlmRuntimeConfig",
    "get_runtime_config",
    "update_runtime_config",
    "build_gateway",
    "assign_country_models",
    "build_country_gateways",
    "probe_llm",
    "probe_models",
]

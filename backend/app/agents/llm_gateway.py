"""OpenAI Chat Completions 兼容兼容接口适配（施工步骤 4 / §11.5）。"""
from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Optional, Protocol
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError

from app.agents.errors import LlmConfigError, LlmTimeout, LlmTransportError
from app.agents.prompt_guardrails import ensure_prompt_text_clean
from app.agents.tokens import estimate_tokens

LLM_ROLE_LEADER = "leader"
LLM_ROLE_REPAIR = "repair"
LLM_ROLE_NARRATOR = "narrator"
# 五席朝议的席位调用角色（施工文档 §7.2）。修复轮仍复用 LLM_ROLE_REPAIR。
LLM_ROLE_MINISTER = "minister"

# 朝廷启用时的单国并发下限（§1.3 / §7.2）：低于 2 会把同波两席串行化，
# 三波屏障就退化成五次串行调用。
COURT_MIN_PER_COUNTRY_CONCURRENCY = 2


# 传输画像（§6.5）：兼容接口能力决定实际请求形态，必须随调用记录落盘。
PROFILE_SINGLE_MESSAGE = "plain_text_single_message"
PROFILE_SYSTEM_PLUS_USER = "system_plus_user"


@dataclass
class LlmConfig:
    base_url: str = "http://127.0.0.1:8080/v1"
    api_key: str = "changeme"
    model: str = "gpt-5.4"
    temperature: float = 0.7
    max_tokens: int = 512
    timeout_seconds: float = 120.0
    transport_retries: int = 2
    # §6.5：当前兼容服务端既不支持 system 角色，也不支持采样参数。
    # 默认按“最小能力”假设工作；探测到支持后才打开，绝不把正确性建立在它们之上。
    supports_system_role: bool = False
    supports_sampling_params: bool = False


@dataclass
class LlmResult:
    text: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: int
    usage_estimated: bool = False
    attempts: int = 1
    # 实际发送给模型的完整文本（合并后），用于前端与语料导出如实展示。
    request_text: str = ""
    transport_profile: str = PROFILE_SINGLE_MESSAGE


class Transport(Protocol):
    def __call__(
        self, method: str, url: str, headers: dict, body: bytes, timeout: float
    ) -> tuple[int, dict, bytes]: ...


def _urllib_transport(method, url, headers, body, timeout):
    req = urlrequest.Request(url, data=body, headers=headers, method=method)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            return (
                resp.getcode(),
                {k.lower(): v for k, v in resp.getheaders()},
                resp.read(),
            )
    except HTTPError as exc:
        return (exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read())
    except URLError as exc:
        if isinstance(exc.reason, TimeoutError) or "timed out" in str(exc.reason).lower():
            raise LlmTimeout(str(exc)) from exc
        raise LlmTransportError(str(exc)) from exc
    except TimeoutError as exc:
        raise LlmTimeout(str(exc)) from exc


def mask_headers(headers: dict) -> dict:
    masked = {}
    for k, v in headers.items():
        if k.lower() == "authorization":
            masked[k] = "Bearer ***"
        else:
            masked[k] = v
    return masked


def extract_model_ids(payload) -> list[str]:
    """把 /models 的响应体归一化为去重且保序的模型名列表。

    兼容接口实现五花八门：OpenAI 标准是 ``{"data": [{"id": ...}]}``，但实际见过
    ``{"models": [...]}``、裸数组、以及元素直接是字符串而非对象的形态。
    只要能认出其中任何一种就返回列表；完全认不出才判为不可解析。
    """
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = []
        for key in ("data", "models", "result"):
            value = payload.get(key)
            if isinstance(value, list):
                items = value
                break
    else:
        raise LlmTransportError(f"models 响应既不是对象也不是数组: {type(payload).__name__}")

    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            raw = item.get("id") or item.get("name") or item.get("model")
            name = str(raw).strip() if raw is not None else ""
        else:
            name = ""
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def _short(b: bytes, limit: int = 200) -> str:
    try:
        s = b.decode("utf-8", errors="replace")
    except Exception:
        s = repr(b)
    return s[:limit]


class LlmConcurrencyCoordinator:
    """多网关共享的限流器（施工文档 §7.2）。

    为什么必须抽出来：旧实现把全局信号量放在每个 ``LlmGateway`` 实例上。
    “各国随机分配模型”开启后每个模型一个网关，全局并发就被模型数默默乘大；
    五席上线后还会再乘一次。本类把全局名额与分国名额集中到一个对象，
    所有网关共享同一份。

    并发键永远是 ``country_id``；席位不得拼进键里伪造并发度（§7.2 末句）。

    Args:
        global_concurrency: 进程级同时在飞请求上限，必须 >= 1。
        per_country_concurrency: 单国同时在飞请求上限，必须 >= 1。
            朝廷启用时需 >= ``COURT_MIN_PER_COUNTRY_CONCURRENCY``，否则同波两席被串行化。

    Raises:
        ValueError: 任一容量小于 1。
    """

    def __init__(
        self, *, global_concurrency: int = 4, per_country_concurrency: int = 1
    ) -> None:
        if int(global_concurrency) < 1:
            raise ValueError(f"global_concurrency 必须 >= 1，实为 {global_concurrency!r}")
        if int(per_country_concurrency) < 1:
            raise ValueError(
                f"per_country_concurrency 必须 >= 1，实为 {per_country_concurrency!r}"
            )
        self._global_capacity = int(global_concurrency)
        self._per_country_capacity = int(per_country_concurrency)
        self._global_sem = threading.BoundedSemaphore(self._global_capacity)
        self._per_country_locks: dict[str, threading.Semaphore] = {}
        self._locks_mutex = threading.Lock()

    @property
    def global_capacity(self) -> int:
        """进程级并发上限。"""
        return self._global_capacity

    @property
    def per_country_capacity(self) -> int:
        """单国并发上限。"""
        return self._per_country_capacity

    def country_semaphore(self, country_id: str) -> threading.Semaphore:
        """取（必要时建立）某国的信号量。线程安全。"""
        with self._locks_mutex:
            sem = self._per_country_locks.get(country_id)
            if sem is None:
                sem = threading.BoundedSemaphore(self._per_country_capacity)
                self._per_country_locks[country_id] = sem
            return sem

    @contextmanager
    def slot(self, country_id: str):
        """获取一个调用名额（先分国后全局，避免死锁）。

        Args:
            country_id: 并发键。同一国家的所有席位共用这把锁。

        Yields:
            None。退出上下文时必定释放两把信号量，包括抛异常路径。
        """
        c_sem = self.country_semaphore(country_id)
        c_sem.acquire()
        try:
            self._global_sem.acquire()
            try:
                yield
            finally:
                self._global_sem.release()
        finally:
            c_sem.release()


class LlmGateway:
    def __init__(self, config: LlmConfig, *, transport=None,
                 global_concurrency: int = 4, per_country_concurrency: int = 1,
                 coordinator: Optional[LlmConcurrencyCoordinator] = None):
        """构造网关。

        Args:
            config: 传输与模型配置。
            transport: 可注入的传输函数（测试替身）。
            global_concurrency: 仅在未传 ``coordinator`` 时用于自建私有限流器。
            per_country_concurrency: 同上。
            coordinator: 共享限流器。多个模型的网关应传同一个实例，
                否则全局并发会被模型数放大（§1.3 已知缺口）。
        """
        self.config = config
        self._transport = transport or _urllib_transport
        self.coordinator = coordinator or LlmConcurrencyCoordinator(
            global_concurrency=global_concurrency,
            per_country_concurrency=per_country_concurrency,
        )

    def compose_request(self, system: str, user: str) -> tuple[list[dict], str, str]:
        """按兼容接口能力组装消息。

        不支持 system 角色时（默认），system 段必须前置合并进同一条 user 消息，
        否则身份与输出协议会被兼容接口静默丢弃（实测缺陷，见规格 §6.5）。
        """
        system = (system or "").strip()
        user = user or ""
        if self.config.supports_system_role and system:
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ]
            return messages, f"{system}\n\n{user}", PROFILE_SYSTEM_PLUS_USER
        merged = f"{system}\n\n{user}" if system else user
        return (
            [{"role": "user", "content": merged}],
            merged,
            PROFILE_SINGLE_MESSAGE,
        )

    def call(self, *, role: str, system: str = "", user: str = "",
             country_id: str = "__global__",
             temperature: Optional[float] = None,
             max_tokens: Optional[int] = None,
             seat: Optional[str] = None,
             timeout_seconds: Optional[float] = None,
             transport_retries: Optional[int] = None) -> LlmResult:
        """发起一次模型调用。

        Args:
            role: 调用角色（``LLM_ROLE_*``），只用于日志与统计。
            system: 系统段文本；兼容接口不支持 system 角色时会被前置合并。
            user: 用户段文本。
            country_id: 并发键。同国所有席位共用一把分国信号量。
            temperature: 覆写采样温度；``None`` 用配置值。
            max_tokens: 覆写输出上限；``None`` 用配置值。
            seat: 席位标签，仅用于日志归属。**不参与并发键**（§7.2）。
            timeout_seconds: 本次调用的超时覆写；``None`` 用配置值。必须 > 0。
            transport_retries: 本次调用的传输重试次数覆写；``None`` 用配置值。
                朝议大臣会显式传入当前网关的总重试配置，因此与君主共用同一
                次数；重试次数为初次请求之外的额外尝试次数。

        Returns:
            LlmResult: 含文本、token 计数、延迟、实际请求全文与传输画像。

        Raises:
            ValueError: ``timeout_seconds <= 0`` 或 ``transport_retries < 0``。
            PromptEncodingError: system 或 user 中含乱码替代字符、非法控制字符等。
            LlmConfigError: 兼容接口返回 4xx（配置/鉴权类错误，不重试）。
            LlmTimeout: 传输超时且重试次数耗尽。
            LlmTransportError: 其他传输失败或响应不可解析。
        """
        ensure_prompt_text_clean(system or "", label=f"{role}.system")
        ensure_prompt_text_clean(user or "", label=f"{role}.user")
        cfg = self.config
        if timeout_seconds is not None and float(timeout_seconds) <= 0:
            raise ValueError(f"timeout_seconds 必须 > 0，实为 {timeout_seconds!r}")
        if transport_retries is not None and int(transport_retries) < 0:
            raise ValueError(f"transport_retries 必须 >= 0，实为 {transport_retries!r}")
        eff_timeout = cfg.timeout_seconds if timeout_seconds is None else float(timeout_seconds)
        eff_retries = (
            cfg.transport_retries if transport_retries is None else int(transport_retries)
        )
        self.last_seat = seat
        messages, request_text, profile = self.compose_request(system, user)
        payload: dict = {"model": cfg.model, "messages": messages}
        if cfg.supports_sampling_params:
            payload["temperature"] = (
                cfg.temperature if temperature is None else temperature
            )
            payload["max_tokens"] = (
                cfg.max_tokens if max_tokens is None else max_tokens
            )
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg.api_key}",
        }
        url = cfg.base_url.rstrip("/") + "/chat/completions"
        prompt_estimate = estimate_tokens(request_text)

        with self.coordinator.slot(country_id):
            result = self._execute(
                url,
                headers,
                body,
                prompt_estimate,
                timeout_seconds=eff_timeout,
                transport_retries=eff_retries,
            )
            result.request_text = request_text
            result.transport_profile = profile
            return result

    def _execute(self, url, headers, body, prompt_estimate, *,
                 timeout_seconds: float, transport_retries: int):
        attempts_max = 1 + transport_retries
        last_exc = None
        started = time.time()
        for attempt in range(1, attempts_max + 1):
            try:
                status, _resp_headers, resp_body = self._transport(
                    "POST", url, headers, body, timeout_seconds
                )
            except LlmTimeout as exc:
                last_exc = exc
                if attempt >= attempts_max:
                    raise
                continue
            except LlmTransportError as exc:
                last_exc = exc
                if attempt >= attempts_max:
                    raise
                continue

            if 200 <= status < 300:
                return self._parse_success(resp_body, prompt_estimate, started, attempt)
            if 400 <= status < 500:
                raise LlmConfigError(f"LLM 网关返回 {status}: {_short(resp_body)}")
            last_exc = LlmTransportError(f"HTTP {status}: {_short(resp_body)}")
            if attempt >= attempts_max:
                raise last_exc
        raise last_exc or LlmTransportError("unknown transport failure")

    def _parse_success(self, resp_body, prompt_estimate, started, attempts):
        try:
            data = json.loads(resp_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LlmTransportError(f"不可解析的响应体: {exc}") from exc
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LlmTransportError(f"响应缺少 choices[0].message.content: {exc}") from exc
        usage = data.get("usage") or {}
        estimated = False
        pt = usage.get("prompt_tokens")
        ct = usage.get("completion_tokens")
        tt = usage.get("total_tokens")
        if pt is None or ct is None or tt is None:
            estimated = True
            pt = pt or prompt_estimate
            ct = ct or estimate_tokens(text)
            tt = tt or (pt + ct)
        latency = int((time.time() - started) * 1000)
        return LlmResult(
            text=text,
            prompt_tokens=int(pt),
            completion_tokens=int(ct),
            total_tokens=int(tt),
            latency_ms=latency,
            usage_estimated=estimated,
            attempts=attempts,
        )

    def selfcheck_models(self) -> list[str]:
        """能力探测：GET {base_url}/models，返回可用模型名列表（§15.1）。

        失败一律抛出，由调用方（runtime_config.probe_models）转成可展示的结果，
        因为「兼容接口没实现 /models」是常态而不是故障，不应让整个设置页报错。
        """
        url = self.config.base_url.rstrip("/") + "/models"
        headers = {"Authorization": f"Bearer {self.config.api_key}"}
        status, _hdrs, body = self._transport(
            "GET", url, headers, b"", self.config.timeout_seconds
        )
        if not (200 <= status < 300):
            raise LlmConfigError(f"/models 返回 {status}: {_short(body)}")
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LlmTransportError(f"models 响应不可解析: {exc}") from exc
        return extract_model_ids(data)

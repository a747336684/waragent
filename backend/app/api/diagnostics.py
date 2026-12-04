"""两个互不干扰的导出接口。

A. 语料导出（事后分析不同模型的“性格”）
   GET /api/simulations/{id}/agent-calls/export?format=text|json|jsonl
   只包含：模型输入（system + user prompt）、模型输出（原文）、
   以及必要元信息（回合、国家、模型名、temperature 无法得知则省、token、延迟）
   以及该回复最终落实的动作摘要（主军事动作 / 外交动作 / 对外发言）。
   不包含任何程序错误码、堆栈、修复轮噪声。

B. 错误日志导出（诊断程序 bug）
   GET /api/simulations/{id}/diagnostics/export?format=text|json
   只包含：最后一次回合失败的异常与完整 traceback、每次非 COMPLETED 调用的
   错误码/合法值/降级原因、修复轮情况，以及错误码统计。
   为了定位问题，只附带出错调用的 AI 原文片段（默认截断）。

GET /api/simulations/{id}/diagnostics/last-error 保留（轻量查看）。
"""
from __future__ import annotations

import json
from collections import Counter
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse

from app.api._diagnostic_classification import diagnostic_flags
from app.api._deps import get_db

router = APIRouter(prefix="/api/simulations", tags=["diagnostics"])

# 最后一次回合失败的现场（进程内，按 sim_id 保存）。由 app/api/turns.py 写入。
_LAST_TURN_ERRORS: dict[str, dict] = {}

_ERROR_SNIPPET_CHARS = 1200


def record_turn_error(sim_id: str, payload: dict) -> None:
    _LAST_TURN_ERRORS[sim_id] = payload


def get_turn_error(sim_id: str) -> Optional[dict]:
    return _LAST_TURN_ERRORS.get(sim_id)


def _collect(sim_id: str, turn: Optional[int], country_id: Optional[str]) -> list[dict]:
    """读取 agent_calls 并附上同回合同国的冻结命令。"""
    db = get_db()
    clauses = ["simulation_id=?"]
    params: list = [sim_id]
    if turn is not None:
        clauses.append("turn=?")
        params.append(turn)
    if country_id is not None:
        clauses.append("country_id=?")
        params.append(country_id)
    where = " AND ".join(clauses)
    with db.transaction() as tx:
        sim = tx.execute("SELECT id FROM simulations WHERE id = ?", (sim_id,)).fetchone()
        if sim is None:
            raise HTTPException(status_code=404, detail=f"simulation {sim_id} not found")
        call_rows = tx.execute(
            f"SELECT payload_json FROM agent_calls WHERE {where} ORDER BY turn, country_id",
            params,
        ).fetchall()
        cmd_rows = tx.execute(
            f"SELECT turn, country_id, payload_json FROM commands WHERE {where}", params
        ).fetchall()

    commands = {
        (int(r["turn"]), r["country_id"]): json.loads(r["payload_json"]) for r in cmd_rows
    }
    out: list[dict] = []
    for row in call_rows:
        call = json.loads(row["payload_json"])
        key = (int(call.get("turn", 0)), call.get("country_id", ""))
        # §14.1：五席四字段一律显式补齐。旧存档的 agent_calls 里压根没有这四个键，
        # 若原样透传，调用方就得对「键缺失」和「键为 null」写两套判断。补齐后
        # 旧字段原样保留，新字段恒定存在，契约才是稳的。
        out.append(
            {
                **call,
                "seat": call.get("seat"),
                "wave": call.get("wave"),
                "court_session_id": call.get("court_session_id", ""),
                "seat_outcome": call.get("seat_outcome"),
                "frozen_command": commands.get(key),
            }
        )
    return out


def _outcome_summary(cmd: Optional[dict]) -> dict:
    """从冻结命令里提取分析性格所需的最小信息。"""
    if not cmd:
        return {}
    # v1.35：冻结命令里的 military 现在是最多 3 个槽位的列表；兼容旧数据中单个 dict 的情形。
    military_raw = cmd.get("military") or []
    if isinstance(military_raw, dict):
        military_slots = [military_raw]
    else:
        military_slots = list(military_raw)
    diplomatic = cmd.get("diplomatic") or []
    return {
        # v1.35.3：展示优先用 target_display（AI 当时填的格坐标），避免把
        # front_xxx / 地区 ID 这类引擎内部标识直接丢给使用者；旧数据无该字段时回退到 target_id。
        "main_actions": [
            {
                "action": mil.get("action"),
                "target": mil.get("target_display") or mil.get("target_id"),
                "commitment": mil.get("commitment"),
            }
            for mil in military_slots
        ],
        "main_action": military_slots[0].get("action") if military_slots else None,
        "target": (military_slots[0].get("target_display") or military_slots[0].get("target_id")) if military_slots else None,
        "commitment": military_slots[0].get("commitment") if military_slots else None,
        "diplomatic_actions": [
            {
                "action": d.get("action"),
                "target": d.get("target_country_id"),
                "content": (d.get("payload") or {}).get("content"),
            }
            for d in diplomatic
        ],
        "assessment": cmd.get("assessment"),
        "strategic_goal": cmd.get("strategic_goal"),
        "public_message": cmd.get("public_message"),
        "degraded": cmd.get("degraded"),
    }


# ============================================================ A. 语料导出
@router.get("/{sim_id}/agent-calls/export")
def export_agent_calls(
    sim_id: str,
    turn: Optional[int] = Query(default=None, description="只导出某一回合"),
    country_id: Optional[str] = Query(default=None, description="只导出某一国家"),
    format: str = Query(default="text", pattern="^(json|jsonl|text)$"),
    include_degraded: bool = Query(
        default=False,
        description="是否包含未成功的调用（默认只导出模型真正回复过的样本）",
    ),
):
    """导出模型输入/输出语料，用于事后分析不同模型的“性格”。不含程序错误信息。"""
    calls = _collect(sim_id, turn, country_id)
    samples: list[dict] = []
    for c in calls:
        raw = c.get("raw_response") or ""
        if not include_degraded and not raw.strip():
            continue  # 根本没有模型输出（例如传输失败降级），不属于语料
        samples.append(
            {
                "turn": c.get("turn"),
                "country_id": c.get("country_id"),
                "model": c.get("model") or "",
                # §6.5：导出的必须是实际发送给模型的请求全文。单消息投递下
                # prompt_system 为空，旧数据（system + user 两段）则拼接后呈现。
                "input_system": c.get("prompt_system") or "",
                "input_user": c.get("prompt_user") or "",
                "input_sent": "\n\n".join(
                    x for x in [c.get("prompt_system") or "", c.get("prompt_user") or ""] if x
                ),
                "transport_profile": c.get("transport_profile") or "",
                "output": c.get("raw_response_repair") or raw,
                "output_first_round": raw,
                "prompt_tokens": c.get("prompt_tokens"),
                "completion_tokens": c.get("completion_tokens"),
                "latency_ms": c.get("latency_ms"),
                "created_at": c.get("created_at"),
                "decision": _outcome_summary(c.get("frozen_command")),
            }
        )

    if format == "json":
        return {
            "simulation_id": sim_id,
            "sample_count": len(samples),
            "models": sorted({s["model"] for s in samples if s["model"]}),
            "samples": samples,
        }

    if format == "jsonl":
        # 每行一个样本，方便用脚本/表格工具做模型对比。
        body = "\n".join(json.dumps(s, ensure_ascii=False) for s in samples)
        return PlainTextResponse(body, media_type="application/x-ndjson")

    lines: list[str] = [
        f"# AI 回复语料导出 · simulation={sim_id}",
        f"# 样本数：{len(samples)}；模型：{', '.join(sorted({s['model'] for s in samples if s['model']})) or '(未记录)'}",
        "# 本文件只包含模型输入、模型输出与必要元信息，不包含程序错误日志。",
        "",
    ]
    for s in samples:
        d = s["decision"]
        dip = "; ".join(
            f"{x.get('action')}->{x.get('target')}" for x in d.get("diplomatic_actions") or []
        ) or "(无)"
        # v1.35.3：主军事动作已是 1~3 个。旧导出行只打印第一槽，导致第 2、3 个动作
        # 在语料与诊断里完全看不见（无法核实它们到底有没有被执行）。这里改成逐槽列出。
        slots = d.get("main_actions") or []
        if not slots:
            slots = [{"action": d.get("main_action"), "target": d.get("target"), "commitment": d.get("commitment")}]
        mil = " | ".join(
            f"{i}. {x.get('action')}"
            + (f" 目标={x.get('target')}" if x.get("target") is not None else "")
            + (f" commitment={x.get('commitment')}" if x.get("commitment") is not None else "")
            for i, x in enumerate(slots, 1)
        ) or "(无)"
        lines += [
            "=" * 78,
            f"## 回合 {s['turn']} · {s['country_id']} · model={s['model'] or '(未记录)'} "
            f"· tokens {s['prompt_tokens']}/{s['completion_tokens']} · {s['latency_ms']}ms "
            f"· 传输={s['transport_profile'] or '(未记录)'}",
            f"决策落实：军事动作({len(slots)})：{mil}",
            f"            外交：{dip}",
            "",
            "--- 模型输入（实际发送的请求全文）---",
            s["input_sent"] or "(未记录：该回合在本功能上线前产生)",
            "",
            "--- 模型输出 ---",
            s["output"] or "(空)",
            "",
        ]
    return PlainTextResponse("\n".join(lines))


# ======================================================== B. 错误日志导出
@router.get("/{sim_id}/diagnostics/export")
def export_diagnostics(
    sim_id: str,
    turn: Optional[int] = Query(default=None, description="只看某一回合"),
    country_id: Optional[str] = Query(default=None, description="只看某一国家"),
    format: str = Query(default="text", pattern="^(json|text)$"),
    include_raw: bool = Query(
        default=True, description="是否附带出错调用的 AI 原文片段（截断）"
    ),
):
    """导出程序诊断日志：回合失败堆栈 + 所有未成功调用的错误码。不含完整 prompt。"""
    calls = _collect(sim_id, turn, country_id)
    problems: list[dict] = []
    for c in calls:
        parse_errors = c.get("parse_errors") or []
        status = c.get("status")
        is_problem, degraded_command = diagnostic_flags(c)
        if not is_problem:
            continue
        item = {
            "turn": c.get("turn"),
            "country_id": c.get("country_id"),
            "status": status,
            "validation_code": c.get("validation_code") or "",
            "parse_errors": parse_errors,
            "repair_used": c.get("repair_used"),
            "degraded_command": degraded_command,
            "model": c.get("model") or "",
            "latency_ms": c.get("latency_ms"),
        }
        if include_raw:
            item["raw_response_snippet"] = (c.get("raw_response") or "")[
                :_ERROR_SNIPPET_CHARS
            ]
        problems.append(item)

    code_counts = Counter(p["validation_code"] for p in problems if p["validation_code"])
    last_error = get_turn_error(sim_id)

    if format == "json":
        return {
            "simulation_id": sim_id,
            "total_calls": len(calls),
            "problem_calls": len(problems),
            "error_code_counts": dict(code_counts),
            "last_turn_error": last_error,
            "problems": problems,
        }

    lines: list[str] = [
        f"# 错误日志导出 · simulation={sim_id}",
        f"# 总调用 {len(calls)}，异常调用 {len(problems)}",
        f"# 错误码统计：{dict(code_counts) or '(无)'}",
        "",
        "=" * 78,
        "## 最后一次回合失败",
    ]
    if last_error:
        lines += [
            f"{last_error.get('error_type')}: {last_error.get('message')}",
            "",
            last_error.get("traceback", ""),
        ]
    else:
        lines.append("(本进程尚未记录到回合失败；重启后该记录会清空)")
    lines.append("")

    for p in problems:
        lines += [
            "=" * 78,
            f"## 回合 {p['turn']} · {p['country_id']} · status={p['status']} "
            f"· code={p['validation_code'] or '(无)'} · repair={p['repair_used']} "
            f"· degraded={p['degraded_command']}",
            "--- 错误明细 ---",
            ("\n".join(p["parse_errors"]) or "(无)"),
        ]
        if include_raw:
            lines += [
                "--- AI 原文片段（截断）---",
                p.get("raw_response_snippet") or "(空)",
            ]
        lines.append("")
    return PlainTextResponse("\n".join(lines))


@router.get("/{sim_id}/diagnostics/last-error")
def last_turn_error(sim_id: str):
    return {"simulation_id": sim_id, "last_turn_error": get_turn_error(sim_id)}

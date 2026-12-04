"""SSE in-process broadcaster (Step 9).

All phases of TurnOrchestrator publish events here; the SSE stream
endpoint subscribes.  No FastAPI dependency -- pure asyncio + threading.
"""
from __future__ import annotations

import asyncio
import json
import threading
from typing import Any


class SSEBroadcaster:
    """Thread-safe pub/sub hub for SSE events.

    * Producers (sync threads) call :meth:`publish`.
    * Consumers (async) iterate :meth:`subscribe`.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queues: list[asyncio.Queue[dict | None]] = []
        # Ordered event log for a running simulation (flushed on turn end).
        self._turn_log: list[dict] = []

    # ---------------------------------------------------------------- produce
    def publish(self, sim_id: str, event_type: str, payload: dict[str, Any]) -> None:
        """Publish a single SSE event.  Safe to call from any thread."""
        msg = {"event": event_type, "data": {"simulation_id": sim_id, **payload}}
        with self._lock:
            # _turn_log 必须与 _queues 共用同一把锁：否则 flush_turn_log 的
            # "拷贝后重置" 与并发 append 交错时会丢失事件。
            self._turn_log.append(msg)
            dead: list[asyncio.Queue] = []
            for q in self._queues:
                try:
                    q.put_nowait(msg)
                except asyncio.QueueFull:
                    dead.append(q)
            for q in dead:
                try:
                    self._queues.remove(q)
                except ValueError:
                    pass

    def flush_turn_log(self) -> list[dict]:
        """Return and clear the turn event log."""
        with self._lock:
            log = list(self._turn_log)
            self._turn_log = []
        return log

    # ---------------------------------------------------------------- consume
    def add_queue(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._queues.append(q)

    def remove_queue(self, q: asyncio.Queue) -> None:
        with self._lock:
            try:
                self._queues.remove(q)
            except ValueError:
                pass

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def format_sse(event: str, data: Any) -> str:
        """Format a single SSE frame."""
        payload = json.dumps(data, ensure_ascii=False)
        return f"event: {event}\ndata: {payload}\n\n"


# Module-level singleton -- shared across the whole process.
_broadcaster = SSEBroadcaster()


def get_broadcaster() -> SSEBroadcaster:
    return _broadcaster


__all__ = ["SSEBroadcaster", "get_broadcaster"]

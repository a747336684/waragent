
"""Shared FastAPI dependencies (Step 9)."""
from __future__ import annotations

from app.persistence.database import Database

_db: Database | None = None


def init_db(path: str) -> Database:
    global _db
    _db = Database(path)
    return _db


def get_db() -> Database:
    if _db is None:
        raise RuntimeError("Database not initialised; call init_db() at startup")
    return _db


__all__ = ["init_db", "get_db"]

"""/health 端点冒烟测试（施工步骤 1）。"""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi", reason="requires fastapi")
from fastapi.testclient import TestClient

from app.main import app


def test_health_endpoint_returns_ok() -> None:
    """/health 应返回 200 与结构化 JSON。"""
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["step"] == 1
    assert isinstance(body["version"], str) and body["version"]

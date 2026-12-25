from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "rn_data"
    monkeypatch.setenv("PDV_DATA_DIR", str(data_dir))
    monkeypatch.setenv("PDV_DB_PATH", str(data_dir / "data" / "test.db"))
    monkeypatch.setenv("PDV_SECRET_KEY", "test-secret-key-with-at-least-32-bytes!!")

    from app import config
    config.reload_settings()

    from app.main import create_app
    app = create_app()
    with TestClient(app) as tc:
        yield tc


def auth_headers(client: TestClient, username: str, password: str) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}

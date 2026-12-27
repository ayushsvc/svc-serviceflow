import ast
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import app


def test_scheduler_defaults_avoid_aggressive_polling_and_allow_disable() -> None:
    settings = Settings(jwt_secret="x" * 32, debug=True)
    assert settings.scheduler_enabled is True
    assert settings.scheduler_interval_seconds >= 900

    disabled = Settings(
        jwt_secret="x" * 32,
        debug=True,
        scheduler_enabled=False,
        scheduler_interval_seconds=1800,
    )
    assert disabled.scheduler_enabled is False
    assert disabled.scheduler_interval_seconds == 1800

    with pytest.raises(ValueError):
        Settings(jwt_secret="x" * 32, debug=True, scheduler_interval_seconds=10)


def test_db_engine_kwargs_disable_statement_cache_for_pgbouncer_pooler() -> None:
    from app.core.db import build_engine_kwargs

    pooler_kwargs = build_engine_kwargs(
        "postgresql+asyncpg://user:pass@ep-sweet-hat-pooler.us-east-2.aws.neon.tech/neondb?ssl=require"
    )
    assert pooler_kwargs["pool_pre_ping"] is True
    assert pooler_kwargs["pool_recycle"] == 300
    assert pooler_kwargs["connect_args"]["statement_cache_size"] == 0

    sqlite_kwargs = build_engine_kwargs("sqlite+aiosqlite:///./test.db")
    assert sqlite_kwargs["connect_args"] == {"check_same_thread": False}


def test_ready_and_deep_health_report_database_status() -> None:
    client = TestClient(app)

    shallow = client.get("/health")
    assert shallow.status_code == 200
    assert shallow.json()["status"] == "ok"

    class _HealthyConn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, *_args, **_kwargs):
            return 1

    class _FailingEngine:
        def connect(self):
            raise RuntimeError("quota exceeded")

    class _HealthyEngine:
        def connect(self):
            return _HealthyConn()

    with patch("app.main.engine", _HealthyEngine()):
        ok_ready = client.get("/ready")
        assert ok_ready.status_code == 200
        assert ok_ready.json()["database"] == "ok"

        ok_deep = client.get("/health?deep=1")
        assert ok_deep.status_code == 200
        assert ok_deep.json()["database"] == "ok"

    with patch("app.main.engine", _FailingEngine()):
        fail_ready = client.get("/ready")
        assert fail_ready.status_code == 503
        assert fail_ready.json()["database"] == "unavailable"

        fail_deep = client.get("/health?deep=1")
        assert fail_deep.status_code == 503
        assert fail_deep.json()["database"] == "unavailable"


def test_worker_tasks_has_no_duplicate_function_definitions() -> None:
    tasks_path = Path(__file__).resolve().parents[1] / "app" / "workers" / "tasks.py"
    tree = ast.parse(tasks_path.read_text(encoding="utf-8"))
    top_level_funcs = [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    duplicates = {name for name in top_level_funcs if top_level_funcs.count(name) > 1}
    assert duplicates == set(), f"Duplicate top-level functions in tasks.py: {sorted(duplicates)}"

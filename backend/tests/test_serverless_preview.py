import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, make_url
from sqlalchemy.pool import NullPool

from backend.config import Settings
from backend.db.database import create_application_engine, require_session_connection


@pytest.mark.parametrize(("path", "data"), [
    ("/webhooks/github", {}),
    ("/installations/1/repos/owner/repo/pulls/1/review", {}),
    ("/reviews/1/autofix", {}),
    ("/reviews/1/autofix/approve", {}),
    ("/reviews/1/autofix/reject", {}),
    ("/installations/1/standards", {"files": {"file": ("rules.md", b"# Example")}}),
])
def test_http_preview_blocks_local_execution(monkeypatch, path, data):
    from backend import main

    monkeypatch.setattr(main, "get_settings", lambda: Settings(_env_file=None, cookie_secure=True))
    preview = main.create_app(http_preview=True)
    response = TestClient(preview).post(path, **data)
    assert response.status_code == 503
    assert response.json()["detail"] == "This operation is unavailable in the HTTP preview."


def test_http_preview_labels_readiness_without_worker_or_chroma(monkeypatch):
    from backend import main
    from backend.api import health

    settings = Settings(_env_file=None, cookie_secure=False)
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(health, "get_settings", lambda: settings)

    def unavailable():
        raise RuntimeError("Synthetic database outage")

    monkeypatch.setattr("backend.db.database.get_engine", unavailable)
    client = TestClient(main.create_app(http_preview=True))
    assert client.get("/health/live").status_code == 200
    result = client.get("/health/ready")
    assert result.status_code == 503
    assert result.json() == {
        "status": "not_ready",
        "checks": {"database": "unavailable", "configuration": "unavailable"},
        "mode": "http_preview",
        "review_execution": "disabled",
    }
    assert client.get("/auth/github/login").status_code == 503


def test_vercel_import_without_analysis_dependencies():
    result = subprocess.run(
        [sys.executable, "-B", "-c", """
import sys
from importlib.abc import MetaPathFinder

class BlockAnalysisDependencies(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'chromadb', 'langgraph', 'semgrep', 'bandit', 'groq', 'openai'}:
            raise AssertionError(f'HTTP import loaded {fullname}')

sys.meta_path.insert(0, BlockAnalysisDependencies())
from app import app
assert app.state.http_preview
"""],
        cwd=Path(__file__).resolve().parents[2],
        check=False, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_neon_transaction_pool_is_rejected_for_session_locks():
    pooled = make_url("postgresql+psycopg2://ep-example-pooler.us-east-2.aws.neon.tech/test?sslmode=require")
    direct = pooled.set(host="ep-example.us-east-2.aws.neon.tech")
    engine = create_application_engine(pooled.render_as_string())
    try:
        assert isinstance(engine.pool, NullPool)
        with pytest.raises(RuntimeError, match="direct PostgreSQL endpoint"):
            require_session_connection(pooled)
        require_session_connection(direct)
        require_session_connection(URL.create("postgresql+psycopg2", host="localhost"))
    finally:
        engine.dispose()

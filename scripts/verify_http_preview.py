"""Exercise the Vercel ASGI app using only its runtime dependencies."""

import asyncio
from importlib.util import find_spec
from unittest.mock import patch

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import config
from backend.db import database
from backend.db.models import Base, User


def github_fixture(request):
    responses = {
        "/login/oauth/access_token": {"access_token": "synthetic-oauth-token"},
        "/user": {"id": 12, "login": "preview-fixture"},
        "/user/installations": {"total_count": 0, "installations": []},
    }
    return httpx.Response(200, json=responses[request.url.path])


async def verify():
    for package in ("chromadb", "langgraph", "semgrep", "bandit", "groq", "openai"):
        assert find_spec(package) is None, package
    key = Fernet.generate_key()
    settings = config.Settings(
        _env_file=None,
        cookie_secure=True,
        cors_allowed_origins="https://preview.example",
        session_secret="synthetic-preview-session-signing-secret",
        token_encryption_key=key.decode(),
        github_app_client_id="fixture-client",
        github_app_client_secret="fixture-client-secret",
        github_app_slug="fixture-app",
    )
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    sessions = sessionmaker(bind=engine)
    try:
        Base.metadata.create_all(engine)
        # The revision is read from the same packaged migration directory as readiness.
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
        assert head
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
            connection.execute(text("INSERT INTO alembic_version VALUES (:head)"), {"head": head})

        client_factory = httpx.Client
        with (
            patch.object(config, "get_settings", return_value=settings),
            patch.object(database, "_engine", engine),
            patch.object(database, "_SessionLocal", sessions),
            patch.object(httpx, "Client", side_effect=lambda **kwargs: client_factory(
                transport=httpx.MockTransport(github_fixture), **kwargs,
            )),
        ):
            from app import app

            assert app.state.http_preview
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://preview.example"
            ) as client:
                assert (await client.get("/health/live")).status_code == 200
                ready = await client.get("/health/ready")
                assert ready.status_code == 200 and ready.json()["review_execution"] == "disabled"
                assert (await client.get("/auth/me")).status_code == 401
                login = await client.get("/auth/github/login")
                assert login.status_code == 200 and "Secure" in login.headers["set-cookie"]
                callback = await client.post(
                    "/auth/github/callback", json={"code": "synthetic", "state": login.json()["state"]},
                )
                assert callback.status_code == 200
                assert (await client.get("/auth/me")).status_code == 200
                bad_origin = await client.post("/auth/logout", headers={"Origin": "https://untrusted.example"})
                assert bad_origin.status_code == 403
                assert (await client.get("/auth/me")).status_code == 200
                for method, path in (
                    ("POST", "/webhooks/github"),
                    ("POST", "/installations/1/repos/owner/repo/pulls/1/review"),
                    ("POST", "/installations/1/standards"),
                    ("DELETE", "/installations/1/standards"),
                    ("POST", "/reviews/1/autofix"),
                    ("POST", "/reviews/1/autofix/approve"),
                    ("POST", "/reviews/1/autofix/reject"),
                ):
                    assert (await client.request(method, path)).status_code == 503, path
                assert (await client.post("/auth/logout")).status_code == 200
                assert (await client.get("/auth/me")).status_code == 401
        with sessions() as db:
            stored = db.scalar(select(User)).access_token_enc
            assert Fernet(key).decrypt(stored.encode()) == b"synthetic-oauth-token"
    finally:
        engine.dispose()


if __name__ == "__main__":
    asyncio.run(verify())

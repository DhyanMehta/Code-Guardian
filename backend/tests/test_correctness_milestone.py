from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text

from backend.api import auth, health
from backend.services import authorization


@pytest.mark.parametrize("pages, expected", [
    ([{}], 502),
    ([{"total_count": 0, "installations": {}}], 502),
    ([{"total_count": True, "installations": []}], 502),
    ([{"total_count": 1, "installations": []}], 502),
    ([{"total_count": 2, "installations": [{"id": 1, "account": {"login": "fixture", "type": "User"}}]},
      {"total_count": 2, "installations": [None]}], 502),
    ([{"total_count": 2, "installations": [{"id": 1, "account": {"login": "fixture", "type": "User"}}]},
      httpx.ReadTimeout("marker"), httpx.ReadTimeout("marker"), httpx.ReadTimeout("marker")], 502),
    ([{"total_count": 0, "installations": []}], 200),
])
def test_oauth_only_syncs_complete_inventory(client, monkeypatch, pages, expected):
    from backend.config import get_settings
    monkeypatch.setattr(get_settings(), "github_app_client_id", "fixture-app")
    monkeypatch.setattr(get_settings(), "github_app_client_secret", "fixture-app-secret")
    from backend.tests.conftest import create_test_auth_env, _TestSessionLocal
    from backend.db.models import UserInstallation

    with _TestSessionLocal() as db:
        user, _ = create_test_auth_env(db)
        identity = {"id": user.github_user_id, "login": user.github_login}

    with patch.object(auth.httpx, "Client") as http:
        github = http.return_value.__enter__.return_value
        github.post.return_value.json.return_value = {"access_token": "opaque-fixture"}
        github.get.side_effect = [Mock(status_code=200, json=lambda: identity), *[
            entry if isinstance(entry, Exception) else Mock(status_code=200, json=lambda data=entry: data)
            for entry in pages
        ]]
        response = client.post("/auth/github/callback", json={"code": "sample", "state": "sample"},
                               cookies={"oauth_state": "sample"})
    assert response.status_code == expected
    assert ("session_jwt" in response.cookies) == (expected == 200)
    with _TestSessionLocal() as db:
        assert db.query(UserInstallation).count() == (0 if expected == 200 else 1)


@pytest.mark.parametrize("status, headers, body, expected, retry", [
    (403, {"X-RateLimit-Remaining": "0", "Retry-After": "75"}, {}, 429, "75"),
    (403, {}, {"message": "You have exceeded a secondary rate limit."}, 429, "60"),
    (403, {}, {"message": "Forbidden"}, 403, None),
    (401, {}, {}, 401, None),
    (429, {"Retry-After": "9"}, {}, 429, "9"),
    (429, {"Retry-After": "invalid"}, {}, 429, "60"),
    (503, {}, {}, 502, None),
])
def test_github_error_classification(status, headers, body, expected, retry, monkeypatch):
    monkeypatch.setattr(authorization.time, "sleep", lambda _: None)
    with patch.object(authorization.httpx, "Client") as http:
        http.return_value.__enter__.return_value.get.return_value = httpx.Response(
            status, headers=headers, json=body, request=httpx.Request("GET", "https://example.invalid"))
        with pytest.raises(HTTPException) as caught:
            authorization.github_json("fixture", "/user")
    assert caught.value.status_code == expected
    assert (caught.value.headers or {}).get("Retry-After") == retry


def test_http_ready_rejects_extra_revision(client, monkeypatch):
    from alembic.script import ScriptDirectory
    engine = create_engine("sqlite://")
    head = ScriptDirectory("backend/db/migrations").get_current_head()
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num TEXT)"))
        for revision in (head, "other"):
            conn.execute(text("INSERT INTO alembic_version VALUES (:revision)"), {"revision": revision})
    monkeypatch.setattr("backend.db.database.get_engine", lambda: engine)
    result = health.readiness(Mock(app=Mock(state=Mock(http_preview=True))))
    assert b'"database":"unavailable"' in result.body


def test_manual_review_reuses_operation():
    from backend.db.models import Base, Installation, Review, User
    from backend.services.review_service import create_review
    from sqlalchemy.orm import Session

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([Installation(id=1, account_login="fixture"),
                    User(id=1, github_user_id=123, github_login="fixture")])
        db.commit()
        args = dict(repo_full_name="fixture/repo", repo_id=22, pr_number=3, head_sha="a"*40,
                    requested_by=1, installation_id=1, manual_request_key="sample")
        first = create_review(db, **args).id
        assert create_review(db, **args).id == first
        assert db.query(Review).count() == 1

def test_manager_quota_is_not_a_denial(monkeypatch):
    def unavailable(*args, **kwargs):
        raise HTTPException(429, "GitHub rate limit reached.")
    monkeypatch.setattr(authorization, "github_json", unavailable)
    with pytest.raises(HTTPException) as caught:
        authorization.is_manager("fixture", "user", "organization", "Organization")
    assert caught.value.status_code == 429


@pytest.mark.parametrize("failure, status", [
    ("profile_shape", 502), ("profile_body", 502), ("exchange", 400), ("sync", 429),
])
def test_callback_failures_are_safe_and_rollback(client, monkeypatch, caplog, failure, status):
    from backend.config import get_settings
    from backend.db.models import User, UserInstallation
    from backend.tests.conftest import create_test_auth_env, _TestSessionLocal

    monkeypatch.setattr(get_settings(), "github_app_client_id", "fixture-app")
    monkeypatch.setattr(get_settings(), "github_app_client_secret", "fixture-app-secret")
    monkeypatch.setattr(authorization.time, "sleep", lambda _: None)
    marker = "confidential-fixture-marker"
    with _TestSessionLocal() as db:
        user, _ = create_test_auth_env(db)
        identity = {"id": user.github_user_id, "login": "updated-fixture"}

    profile = Mock(status_code=200, json=lambda: identity)
    if failure == "profile_body":
        profile = httpx.Response(503, text=marker, request=httpx.Request("GET", "https://example.invalid"))
    elif failure == "profile_shape":
        profile = Mock(status_code=200, json=lambda: {"login": "incomplete"})
    if failure == "sync":
        monkeypatch.setattr(auth, "is_manager", Mock(side_effect=[True, HTTPException(429, "Quota")]))
    inventory = {"total_count": 2, "installations": [
        {"id": 41, "account": {"login": "owner", "type": "User"}},
        {"id": 42, "account": {"login": "org", "type": "Organization"}},
    ]}
    with patch.object(auth.httpx, "Client") as http:
        api = http.return_value.__enter__.return_value
        api.post.return_value.json.return_value = (
            {"error_description": marker} if failure == "exchange" else {"access_token": "fixture"}
        )
        api.get.return_value = profile
        if failure == "sync":
            api.get.side_effect = [profile, Mock(status_code=200, json=lambda: inventory)]
        response = client.post("/auth/github/callback", json={"code": "sample", "state": "sample"},
                               cookies={"oauth_state": "sample"})
    assert response.status_code == status
    assert "session_jwt" not in response.cookies
    assert marker not in response.text and marker not in caplog.text
    with _TestSessionLocal() as db:
        assert db.query(User).one().github_login != identity["login"]
        assert db.query(UserInstallation).count() == 1

def test_manual_api_retry_returns_original_id_without_refetching_pr(client, monkeypatch):
    from backend.api import installations
    from backend.db.models import Review
    from backend.tests.conftest import create_test_auth_env, make_auth_cookies, _TestSessionLocal

    with _TestSessionLocal() as db:
        user, installation = create_test_auth_env(db)
        url = f"/installations/{installation.id}/repos/owner/repo/pulls/3/review"
        cookie = make_auth_cookies(user_id=user.id)
    client.cookies.update(cookie)
    github = Mock()
    pull = github.get_repo.return_value.get_pull.return_value
    pull.head.sha = "a"*40
    pull.base.sha = "b"*40
    pull.base.ref = "main"
    pull.head.repo.full_name = "owner/repo"
    monkeypatch.setattr(installations, "user_github", lambda user: github)
    assert client.post(url).status_code == 422
    headers = {"Idempotency-Key": str(uuid4())}
    original = client.post(url, headers=headers)
    assert original.status_code == 202
    pull.head.sha = "c"*40
    assert client.post(url, headers=headers).json() == original.json()
    github.get_repo.assert_called_once_with(101)
    assert client.post(url.replace("/3/", "/4/"), headers=headers).status_code == 409
    assert client.post(url, headers={"Idempotency-Key": str(uuid4())}).status_code == 202
    assert client.post(url.replace("/owner/repo/", "/owner/other/"), headers=headers).status_code == 403
    with _TestSessionLocal() as db:
        assert db.query(Review).count() == 2


def test_readiness_connection_failure_is_redacted(client, monkeypatch):
    from backend import pilot_app
    from sqlalchemy.exc import OperationalError

    failure = OperationalError("SELECT", None, RuntimeError("confidential-fixture-connection"))
    engine = Mock()
    engine.connect.side_effect = failure
    monkeypatch.setattr("backend.db.database.get_engine", lambda: engine)
    monkeypatch.setattr(pilot_app, "configured_snapshot", lambda: "fixture")
    sessions = Mock()
    sessions.begin.side_effect = failure
    monkeypatch.setattr(pilot_app, "pilot_sessions", lambda: sessions)
    for response in (
        health.readiness(Mock(app=Mock(state=Mock(http_preview=True)))),
        pilot_app.pilot_ready(),
    ):
        assert response.status_code == 503
        assert b"confidential-fixture-connection" not in response.body

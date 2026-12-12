"""Opt-in real PostgreSQL checks in an isolated, disposable schema.

Run with CODEGUARDIAN_TEST_POSTGRES=1. No production tables are modified.
"""
import os
import json
import subprocess
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from backend.config import get_settings
from backend.db.models import Installation, Review, ReviewAgentRun, Finding, ReviewOutbox, ReviewProgress
from backend.services.review_outbox import enqueue_hosted_review
from backend.services.review_service import create_review, run_review, _execute_graph_and_persist
from backend import worker

pytestmark = pytest.mark.skipif(os.getenv("CODEGUARDIAN_TEST_POSTGRES") != "1", reason="Enable isolated PostgreSQL integration with CODEGUARDIAN_TEST_POSTGRES=1")


@pytest.fixture
def pg(monkeypatch):
    schema = "cg_test_" + uuid.uuid4().hex
    monkeypatch.setattr(worker, "LOCK_ID", int(schema[-15:], 16))
    admin = create_engine(get_settings().database_url, connect_args={"connect_timeout": 5})
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(get_settings().database_url, connect_args={"options": f"-c search_path={schema} -c statement_timeout=10000"})
    factory = sessionmaker(bind=engine)
    cfg = Config("alembic.ini")
    try:
        with engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
        monkeypatch.setattr("backend.db.database.get_engine", lambda: engine)
        monkeypatch.setattr("backend.db.database.get_sessionmaker", lambda: factory)
        yield engine, factory, cfg
    finally:
        engine.dispose()
        assert schema.startswith("cg_test_") and len(schema) == 40
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_pooled_application_transactions_rollback_and_reconnect(pg, monkeypatch):
    from sqlalchemy.exc import DBAPIError
    from backend.db import database

    direct, _, _ = pg
    # Exercise real PostgreSQL transactions through the serverless engine settings.
    # The disposable server is direct PostgreSQL, so Neon itself remains unverified.
    monkeypatch.setattr(database, "is_neon_pooler", lambda url: True)
    engine = database.create_application_engine(direct.url.render_as_string(hide_password=False))
    try:
        with engine.connect() as connection:
            first_pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
            assert connection.execute(text("SHOW statement_timeout")).scalar_one() == "30s"
            assert connection.execute(text("SHOW lock_timeout")).scalar_one() == "10s"
            with pytest.raises(DBAPIError):
                connection.execute(text("SELECT 1 / 0"))
            connection.rollback()
            assert connection.execute(text("SELECT 1")).scalar_one() == 1
        with engine.connect() as connection:
            assert connection.execute(text("SELECT pg_backend_pid()")).scalar_one() != first_pid
            assert connection.execute(text("SHOW statement_timeout")).scalar_one() == "30s"
    finally:
        engine.dispose()


def test_migrations_roundtrip_and_running_constraint(pg):
    engine, factory, cfg = pg
    with factory() as db:
        first = create_review(db, repo_full_name="test/repo", pr_number=1, head_sha="a")
        first.status = "running"
        db.commit()
        second = create_review(db, repo_full_name="test/repo", pr_number=1, head_sha="b")
        second.status = "running"
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "f1e2d3c4b5a6")
        command.upgrade(cfg, "head")
        assert conn.execute(text("SELECT count(*) FROM reviews")).scalar() == 2
        assert conn.execute(text("SELECT DISTINCT executor FROM reviews")).scalar_one() == "local"


def test_hosted_review_and_outbox_are_atomic_and_idempotent(pg):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    _, factory, _ = pg
    with factory.begin() as db:
        db.add(Installation(id=123, account_login="fixture"))
    request = dict(
        installation_id=123, repo_id=321, repo_full_name="fixture/repo",
        pr_number=5, head_sha="a" * 40, base_sha="b" * 40, request_key="an-event",
    )
    with factory() as db:
        enqueue_hosted_review(db, **request)
        db.rollback()
    with factory() as db:
        assert db.query(Review).count() == db.query(ReviewOutbox).count() == 0

    ready = Barrier(2)

    def admit():
        with factory.begin() as db:
            ready.wait(timeout=5)
            return enqueue_hosted_review(db, **request)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: admit(), range(2)))
    assert first == second
    with factory() as db:
        assert db.query(Review).count() == db.query(ReviewOutbox).count() == 1
        with pytest.raises(ValueError, match="different PR revision"):
            enqueue_hosted_review(db, **{**request, "head_sha": "c" * 40})


def test_repository_access_cannot_cross_installations_or_follow_a_reused_name(pg, monkeypatch):
    from types import SimpleNamespace

    from backend.services import authorization

    _, sessions, _ = pg
    with sessions.begin() as db:
        installations = [Installation(id=90 + index, account_login=f"tenant-{index}") for index in range(2)]
        db.add_all(installations)
        db.flush()
        db.add_all([
            Review(installation_id=90, repo_full_name="owner/reused", repo_id=700, pr_number=1),
            Review(installation_id=90, repo_full_name="owner/old-name", repo_id=701, pr_number=2),
            Review(installation_id=90, repo_full_name="owner/reused", pr_number=3),
            Review(installation_id=91, repo_full_name="owner/moved", repo_id=701, pr_number=4),
        ])
        user = SimpleNamespace(installation_links=[
            SimpleNamespace(installation=installation) for installation in installations
        ])
        monkeypatch.setattr(authorization, "accessible_repos", lambda _, install: (
            [{"id": 701, "full_name": "owner/renamed"}, {"id": 702, "full_name": "owner/reused"}]
            if install == 90 else []
        ))
        query = db.query(Review).filter(authorization.authorized_review_scope(user))
        assert [row.pr_number for row in query.all()] == [2]


def test_local_worker_ignores_hosted_pending_running_and_delivery(pg):
    _, factory, _ = pg
    with factory.begin() as db:
        db.add_all([
            Review(repo_full_name="fixture/repo", pr_number=5, executor="hosted", status="pending"),
            Review(repo_full_name="fixture/repo", pr_number=6, executor="hosted", status="running"),
            Review(
                repo_full_name="fixture/repo", pr_number=7, executor="hosted",
                status="completed", delivery_status="pending", report_markdown="fixture",
            ),
        ])
    with (
        patch("backend.services.review_service.run_review") as execute,
        patch("backend.services.review_service.deliver_report") as deliver,
    ):
        worker.run_next()
        execute.assert_not_called()
        deliver.assert_not_called()
    with factory() as db:
        assert [review.status for review in db.query(Review).order_by(Review.pr_number)] == [
            "pending", "running", "completed",
        ]


def test_worker_lock_recovery_and_newest_pending(pg):
    engine, factory, _ = pg
    with factory() as db:
        first = create_review(db, repo_full_name="test/repo", pr_number=1, head_sha="a")
        second = create_review(db, repo_full_name="test/repo", pr_number=1, head_sha="b")
        first_id, second_id = first.id, second.id
    with engine.connect() as lock:
        lock.execute(text("SELECT pg_advisory_lock(:id)"), {"id": worker.LOCK_ID})
        with patch("backend.services.review_service.run_review") as execute:
            worker.run_next()
            execute.assert_not_called()
        lock.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": worker.LOCK_ID})
    with patch("backend.services.review_service.run_review") as execute:
        worker.run_next()
        assert execute.call_args.args[1] == second_id
    with factory() as db:
        assert db.get(Review, first_id).status == "skipped"
        second = db.get(Review, second_id)
        second.status = "running"
        second.attempt = get_settings().max_review_attempts
        db.commit()
    worker.run_next()
    with factory() as db:
        assert db.get(Review, second_id).status == "failed"
        assert db.get(Review, second_id).completed_at


def test_atomic_report_and_delivery_failure(pg, tmp_path):
    _, factory, _ = pg
    with factory() as db:
        review = create_review(db, repo_full_name="test/repo", pr_number=2, head_sha="a")
        state = {"agent_outcomes": {name: "ok" for name in ["security", "quality", "test_gap", "documentation"]}}
        with patch("backend.services.review_service._get_changed_files", return_value=[]), patch("backend.services.review_service._get_diff", return_value=""), patch("backend.services.review_service._resolve_review_revision", return_value=("a" * 40, "b" * 40)), patch("backend.services.review_service.build_supervisor_graph") as graph, patch("backend.services.review_service._post_pr_comment", side_effect=RuntimeError("delivery down")):
            graph.return_value.invoke.return_value = state
            _execute_graph_and_persist(db, review, str(tmp_path))
        db.refresh(review)
        assert review.status == "completed" and review.delivery_status == "pending"
        with patch("backend.services.review_service._post_pr_comment", side_effect=RuntimeError("delivery down")):
            worker.run_next()
        db.refresh(review)
        assert review.delivery_status == "failed" and review.delivery_retry_at is not None
        assert "No findings reported." in review.report_markdown
        assert db.query(ReviewAgentRun).filter_by(review_id=review.id).count() == 4
        snapshot = review.report_markdown
        review.delivery_retry_at = datetime.now(timezone.utc)
        db.commit()
        with patch("backend.services.review_service._post_pr_comment"):
            worker.run_next()
        db.refresh(review)
        assert review.delivery_status == "posted" and review.report_markdown == snapshot


@pytest.mark.skipif(os.getenv("CODEGUARDIAN_TEST_RUNTIME") != "1", reason="Requires installed scanners")
@pytest.mark.parametrize("standards_backend", ["chroma", "pinecone-mock"])
def test_real_agents_git_rag_and_saved_report(pg, tmp_path, monkeypatch, request, standards_backend):
    """Real Git/scanners/RAG/graph/DB; LLM responses and GitHub posting are mocked."""
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True, timeout=20).strip()

    git("init")
    git("config", "user.email", "integration@example.invalid")
    git("config", "user.name", "Integration Test")
    source = tmp_path / "app.py"
    source.write_text("# Initial revision\n", encoding="utf-8")
    git("add", "app.py")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    source.write_text("def evaluate(value):\n    assert value\n    return eval(value)\n", encoding="utf-8")
    git("add", "app.py")
    git("commit", "-m", "change")
    head = git("rev-parse", "HEAD")

    # Give this integration its own explicitly relevant standards document. The
    # session collection is shared with tests that replace uploaded standards.
    # Retrieval and embeddings remain real, while the fixture is reproducible.
    policy = (
        "# Function rules\n\napp.py defines 1 function(s) and 0 class(es).\n"
        "function evaluate in app.py is 3 lines long\n"
        "Functions should not exceed 40 lines of logic.\n"
    )
    _, factory, _ = pg
    reader = installation_id = repo_id = None
    if standards_backend == "pinecone-mock":
        from backend.rag.pinecone_store import DIMENSION
        from backend.tests.test_pinecone_standards import mock_reader

        installation_id, repo_id = 419, 101
        with factory.begin() as db:
            db.add(Installation(id=installation_id, account_login="fixture"))
        index, remote, authority, reader = mock_reader(factory, embed=lambda texts: [[0.0] * DIMENSION for _ in texts])
        request.addfinalizer(index.close)
        revision = authority.stage(installation_id, "rules.md", policy)
        authority.activate(reader, installation_id, revision.version, expected_active=None)
        version = revision.version
        repository = SimpleNamespace(id=repo_id, full_name="test/repo")
        monkeypatch.setattr("backend.tools.github_app.get_installation_github",
                            lambda *args, **kwargs: SimpleNamespace(get_repo=lambda repo: repository))
        monkeypatch.setattr("backend.tools.github_app.get_installation_token", lambda _: "local-fixture")
        monkeypatch.setattr("backend.services.review_service.checkout_pr",
                            lambda *args, **kwargs: nullcontext(SimpleNamespace(path=str(tmp_path))))
    else:
        from backend.rag.ingest import ingest, resolve_active_collection

        standards = tmp_path / "fixture_standards"
        standards.mkdir()
        (standards / "rules.md").write_text(policy, encoding="utf-8")
        rag_dir = str(tmp_path / "fixture_chroma")
        monkeypatch.setattr(get_settings(), "chroma_persist_dir", rag_dir)
        ingest(standards_dir=standards, persist_dir=rag_dir)
        version = resolve_active_collection()

    class FakeLLM:
        def __init__(self, *, repository_input):
            assert repository_input

        def complete(self, *, system_prompt, user_prompt, **kwargs):
            if "triaged_severity" in system_prompt:
                return json.dumps({"findings": [dict(fingerprint=item["fingerprint"], triaged_severity=item["severity"], explanation="Mock explanation of scanner evidence.", priority=1) for item in json.loads(user_prompt)]})
            if "test_code" in system_prompt:
                return json.dumps({"test_code": "from app import evaluate\n\ndef test_evaluate():\n    assert evaluate('1') == 1\n", "imports": ["app"]})
            if "docstring" in system_prompt:
                return json.dumps({"docstring": "Evaluate an expression.\n\nArgs:\n    value: Expression to evaluate.\n\nReturns:\n    Evaluated value."})
            return '{"findings": []}'

    for module in ["security_agent", "quality_agent", "test_gap_agent", "documentation_agent"]:
        monkeypatch.setattr(f"backend.agents.{module}.LLMClient", FakeLLM)
    with factory() as db:
        review = create_review(db, repo_full_name="test/repo", pr_number=3, head_sha=head, base_sha=base,
                               installation_id=installation_id, repo_id=repo_id)
        with patch("backend.services.review_service._post_pr_comment") as post:
            if reader is None:
                review.standards_version = version
                _execute_graph_and_persist(db, review, str(tmp_path))
                post.assert_not_called()
                worker.run_next()
                post.assert_called_once()
            else:
                run_review(db, review.id, standards_reader=reader)
                post.assert_not_called()
                assert any(call.url.path == "/query" for call in remote.requests)
        db.refresh(review)
        runs = db.query(ReviewAgentRun).filter_by(review_id=review.id).all()
        assert review.merge_base_sha == base
        assert base in review.report_markdown
        assert len(runs) == 4
        assert all(run.outcome == "ok" for run in runs), [(run.agent, run.outcome, run.notes) for run in runs]
        security = next(run for run in runs if run.agent == "security")
        assert "B307" in security.raw_findings
        findings = db.query(Finding).filter_by(review_id=review.id).all()
        assert {"security", "test_gap", "documentation"} <= {finding.agent for finding in findings}
        assert sum(bool(finding.fix_data) for finding in findings) >= 2
        assert review.standards_version == version
        assert review.status == "completed"
        assert review.delivery_status == ("posted" if reader is None else "pending")
        if reader is not None:
            assert review.attempt == 1
        events = db.query(ReviewProgress).filter_by(review_id=review.id).order_by(ReviewProgress.id).all()
        assert events[-1].stage == 'aggregation' and events[-1].status == 'ok'
        assert len([event for event in events if event.stage == 'agent' and event.status == 'ok']) == 4
        assert "evaluate" in review.report_markdown
        assert "No issues found" not in review.report_markdown

def test_checkpoint_roundtrip_preserves_scanner_evidence(pg):
    from backend.services.agent_checkpoints import AgentCheckpoints
    from backend.tools.results import RawFinding, Severity

    engine, factory, _ = pg
    with factory() as db:
        review = create_review(db, repo_full_name="test/repo", pr_number=1, head_sha="a")
        review_id = review.id
    result = {"agent_outcomes": {"security": "ok"}, "raw_findings": {
        "security": [RawFinding("bandit", "B101", "assert used", Severity.LOW, "app.py", 1)]
    }}
    AgentCheckpoints(engine, review_id, "a").save("security", result)
    assert AgentCheckpoints(engine, review_id, "a").load("security") == result
    assert AgentCheckpoints(engine, review_id, "b").load("security") is None

def test_quality_recovers_saved_batch_after_interruption(pg, monkeypatch):
    from backend.agents.quality_agent import QualityAgent
    from backend.rag.retriever import RetrievalResult, RetrievedPassage
    from backend.services.agent_checkpoints import AgentCheckpoints, quality_checkpoints

    engine, factory, _ = pg
    with factory() as db:
        review = create_review(db, repo_full_name="test/repo", pr_number=1, head_sha="a")
        review_id = review.id
    monkeypatch.setattr("backend.agents.quality_agent._DIFF_PROMPT_CHARS", 65)

    def diff(path):
        return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1 @@\n+value = 1\n"

    class Model:
        calls = []

        def complete(self, **kwargs):
            self.calls.append(kwargs["user_prompt"])
            if len(self.calls) == 2:
                raise KeyboardInterrupt
            return '{"findings": []}'

    def retrieve(query, **_kwargs):
        result = RetrievalResult(query_text=query)
        result.passages = [RetrievedPassage("Use snake case.", "standards.md", 0.1, "rule")]
        return result

    model = Model()
    source = diff("one.py") + diff("App.tsx") + diff("two.py")
    key = quality_checkpoints.set(AgentCheckpoints(engine, review_id, "fixture"))
    try:
        with pytest.raises(KeyboardInterrupt):
            QualityAgent(llm_client=model, retriever_fn=retrieve).run(source)
        result = QualityAgent(llm_client=model, retriever_fn=retrieve).run(source)
    finally:
        quality_checkpoints.reset(key)
    assert len(model.calls) == 3
    assert "one.py" in model.calls[0]
    assert "two.py" in model.calls[1] and model.calls[1] == model.calls[2]
    assert all("App.tsx" not in prompt for prompt in model.calls)
    assert result.outcome.value == "degraded"
    assert "Excluded from Quality: App.tsx" in result.notes

def test_report_delivery_reconciles_existing_comment_and_skips_stale_head(pg):
    from types import SimpleNamespace
    from backend.services.review_service import deliver_report

    _, factory, _ = pg
    with factory() as db:
        db.add(Installation(id=990, account_login="owner"))
        db.commit()
        review = create_review(db, repo_full_name="owner/repo", pr_number=1,
                               head_sha="old", installation_id=990, repo_id=101)
        review.status = "completed"
        review.report_markdown = "Saved report."
        review.delivery_status = "pending"
        db.commit()
        with (
            patch("backend.tools.github_app.get_integration") as get_integration,
            patch("backend.tools.github_app.get_installation_github") as get_github,
        ):
            get_integration.return_value.get_repo_installation.return_value = SimpleNamespace(
                id=990, app_slug="codeguardian", suspended_at=None,
            )
            pr = get_github.return_value.get_repo.return_value.get_pull.return_value
            pr.head.sha = "new"
            pr.get_issue_comments.return_value = []
            deliver_report(db, review)
            assert review.delivery_status == "failed"
            assert review.delivery_retry_at is None
            pr.create_issue_comment.assert_not_called()

            pr.get_issue_comments.return_value = [
                SimpleNamespace(
                    id=123, body=f"<!-- codeguardian-review:{review.id} -->\nSaved report.",
                    user=SimpleNamespace(login="codeguardian[bot]", type="Bot"),
                )
            ]
            deliver_report(db, review)
            assert review.delivery_status == "posted"
            assert review.comment_id == "123"
            pr.create_issue_comment.assert_not_called()


@pytest.mark.parametrize("revisions, expected", [
    (("head",), 200), ((), 503), (("45bd197e0f83",), 503), (("future",), 503),
    (("head", "future"), 503), (("future", "head"), 503),
])
def test_packaged_schema_readiness_in_both_modes(pg, monkeypatch, revisions, expected):
    from alembic.script import ScriptDirectory
    from backend.api.health import readiness
    from backend import pilot_app

    engine, factory, cfg = pg
    head = ScriptDirectory.from_config(cfg).get_current_head()
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM alembic_version"))
        for revision in revisions:
            conn.execute(text("INSERT INTO alembic_version VALUES (:revision)"),
                         {"revision": head if revision == "head" else revision})
    monkeypatch.setattr(pilot_app, "configured_snapshot", lambda: "fixture")
    monkeypatch.setattr(pilot_app, "pilot_sessions", lambda: factory)
    monkeypatch.setattr("backend.api.health.get_settings", lambda: SimpleNamespace(
        cookie_secure=True, require=lambda key: get_settings().token_encryption_key,
    ))
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(http_preview=True)))
    assert readiness(req).status_code == expected
    assert pilot_app.pilot_ready().status_code == expected


def test_concurrent_manual_review_admission_is_scoped_and_separate_from_outbox(pg):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from backend.db.models import User
    from backend.services.review_service import ManualReviewConflict

    _, factory, _ = pg
    with factory.begin() as db:
        db.add_all([Installation(id=1, account_login="one"), Installation(id=2, account_login="two"),
                    User(id=1, github_user_id=11, github_login="actor")])
    args = dict(repo_full_name="fixture/repo", repo_id=22, pr_number=3, head_sha="a"*40,
                requested_by=1, installation_id=1, manual_request_key="sample")
    barrier = Barrier(2)

    def admit():
        with factory() as db:
            barrier.wait(timeout=5)
            return create_review(db, **args).id

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: admit(), range(2)))
    assert first == second
    with factory() as db:
        with pytest.raises(ManualReviewConflict):
            create_review(db, **(args | {"pr_number": 4}))
        for different in ({"manual_request_key": "new"}, {"installation_id": 2}, {"repo_id": 23},
                          {"manual_request_key": None}):
            assert create_review(db, **(args | different)).id != first
        assert db.query(Review).count() == 5
        assert {r.executor for r in db.query(Review)} == {"local"}
        assert db.query(ReviewOutbox).count() == 0

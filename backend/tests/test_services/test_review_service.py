"""Tests for the Review Service (orchestration, persistence, stale sweep, concurrency)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from backend.agents.state import AgentOutcome
from backend.db.models import Base, Finding, Review
from backend.services.review_service import (
    STALE_REVIEW_THRESHOLD_MINUTES,
    create_review,
    run_review,
    start_review,
    sweep_stale_reviews,
    _build_summary,
    _persist_findings,
)
from backend.services.report_builder import AggregatedReport, AgentStatus, UnifiedFinding
from backend.tools.results import Severity


@pytest.fixture
def db_session():
    """Create an in-memory SQLite DB for testing."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine)
    session = TestSession()
    yield session
    session.close()


def test_budgeted_worker_does_not_restart_spent_attempt(db_session, monkeypatch):
    from backend.config import get_settings

    monkeypatch.setattr(get_settings(), "review_provider_request_limit", 6)
    review = create_review(db_session, repo_full_name="owner/repo", pr_number=1, head_sha="head")
    review.attempt = 1
    db_session.commit()
    with patch("backend.services.review_service._run_review_body") as execute:
        run_review(db_session, review.id)
        execute.assert_not_called()
    assert review.status == "failed"
    assert review.attempt == 1
    assert "already been used" in review.summary


class TestCreateReview:
    def test_creates_pending_review(self, db_session):
        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=42,
            head_sha="abc123",
            is_fork=False,
        )
        assert review.id is not None
        assert review.status == "pending"
        assert review.repo_full_name == "owner/repo"
        assert review.pr_number == 42
        assert review.commit_sha == "abc123"
        assert review.is_fork is False

    def test_creates_fork_review(self, db_session):
        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=10,
            head_sha="def456",
            is_fork=True,
        )
        assert review.is_fork is True

    def test_creates_review_with_installation_id(self, db_session):
        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=10,
            head_sha="def456",
            installation_id=123456,
        )
        assert review.installation_id == 123456


class TestRunReviewAndPostCommentAuth:
    def test_run_review_resolves_installation_token(self, db_session):
        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=15,
            head_sha="sha123",
            installation_id=987654,
            repo_id=101,
        )

        with patch("backend.tools.github_app.get_installation_github") as installation_client, \
             patch("backend.tools.github_app.get_installation_token", return_value="inst-token-xyz") as mock_token, \
             patch("backend.services.review_service.checkout_pr") as mock_checkout, \
             patch("backend.services.review_service._execute_graph_and_persist") as mock_exec:
            mock_checkout.return_value.__enter__.return_value.path = "/fake/path"
            installation_client.return_value.get_repo.return_value.id = 101
            installation_client.return_value.get_repo.return_value.full_name = "owner/repo"

            run_review(db_session, review.id, installation_id=987654)

            mock_token.assert_called_once_with(987654)
            mock_checkout.assert_called_once_with("owner/repo", "sha123", "inst-token-xyz")
            mock_exec.assert_called_once()

    def test_run_review_falls_back_to_pat_token(self, db_session):
        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=16,
            head_sha="sha456",
        )

        with patch("backend.services.review_service.checkout_pr") as mock_checkout, \
             patch("backend.services.review_service._execute_graph_and_persist") as mock_exec:
            mock_checkout.return_value.__enter__.return_value.path = "/fake/path"

            run_review(db_session, review.id, installation_id=None)

            mock_checkout.assert_called_once_with("owner/repo", "sha456", "fake-token-for-tests")
            mock_exec.assert_called_once()

    def test_post_pr_comment_uses_installation_github(self, db_session):
        from types import SimpleNamespace
        from backend.services.review_service import _post_pr_comment

        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=20,
            head_sha="sha789",
            installation_id=112233,
            repo_id=101,
        )
        from backend.db.models import Installation
        db_session.add(Installation(id=112233, account_login="owner"))
        review.status = "completed"
        review.report_markdown = "## Comment"
        db_session.commit()

        mock_gh = MagicMock()
        mock_repo = MagicMock()
        mock_pr = MagicMock()
        mock_gh.get_repo.return_value = mock_repo
        mock_repo.get_pull.return_value = mock_pr
        mock_pr.head.sha = "sha789"
        mock_pr.get_issue_comments.return_value = []
        body = f"<!-- codeguardian-review:{review.id} -->\n## Comment"
        mock_pr.create_issue_comment.return_value = SimpleNamespace(
            id=123, body=body, user=SimpleNamespace(login="codeguardian[bot]", type="Bot"),
        )
        integration = MagicMock()
        integration.get_repo_installation.return_value = SimpleNamespace(
            id=112233, app_slug="codeguardian", suspended_at=None,
        )

        with (
            patch("backend.tools.github_app.get_integration", return_value=integration),
            patch("backend.tools.github_app.get_installation_github", return_value=mock_gh) as mock_get_gh,
        ):
            _post_pr_comment(review, "## Comment", installation_id=112233)
            mock_get_gh.assert_called_once_with(112233, retry=0)
            mock_gh.get_repo.assert_called_once_with(101)
            mock_repo.get_pull.assert_called_once_with(20)
            mock_pr.create_issue_comment.assert_called_once_with(body)



class TestStartReview:
    def test_transitions_to_running(self, db_session):
        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=1,
            head_sha="sha1",
        )
        result = start_review(db_session, review)
        assert result is True
        assert review.status == "running"

    def test_concurrent_review_guard_sqlite_fallback(self, db_session):
        """Without Postgres partial index, test the basic state transition logic."""
        review1 = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=1,
            head_sha="sha1",
        )
        start_review(db_session, review1)
        assert review1.status == "running"

        # Second review for same PR — in real Postgres this raises IntegrityError
        # In SQLite we can't test the partial index, but we test the logic paths
        review2 = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=1,
            head_sha="sha2",
        )
        # Simulate what happens when IntegrityError is raised
        from sqlalchemy.exc import IntegrityError

        original_commit = db_session.commit
        call_count = [0]

        def mock_commit():
            call_count[0] += 1
            if call_count[0] == 1:
                raise IntegrityError("", {}, None)
            return original_commit()

        with patch.object(db_session, 'commit', side_effect=mock_commit):
            with patch.object(db_session, 'rollback'):
                with patch.object(db_session, 'merge', return_value=review2):
                    result = start_review(db_session, review2)

        assert result is False
        assert review2.status == "pending"
        assert "Waiting for the running review" in review2.summary


class TestPersistFindings:
    def test_persists_all_findings(self, db_session):
        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=1,
            head_sha="sha1",
        )

        report = AggregatedReport(
            findings=[
                UnifiedFinding(
                    agent="security",
                    severity=Severity.HIGH,
                    title="SQL Injection",
                    detail="Unsafe query",
                    file_path="src/db.py",
                    line=42,
                ),
                UnifiedFinding(
                    agent="test_gap",
                    severity=Severity.MEDIUM,
                    title="Untested: process",
                    detail="Risk 7/10",
                    file_path="src/app.py",
                    line=10,
                    fixable=True,
                    fix_data={"test_code": "def test_process(): pass"},
                ),
            ],
            agent_statuses=[],
        )

        _persist_findings(db_session, review, report)

        findings = db_session.query(Finding).filter_by(review_id=review.id).all()
        assert len(findings) == 2

        sec_finding = next(f for f in findings if f.agent == "security")
        assert sec_finding.severity == "high"
        assert sec_finding.title == "SQL Injection"
        assert sec_finding.fix_data is None

        tg_finding = next(f for f in findings if f.agent == "test_gap")
        assert tg_finding.severity == "medium"
        assert tg_finding.fix_data is not None
        assert json.loads(tg_finding.fix_data)["test_code"] == "def test_process(): pass"


class TestBuildSummary:
    def test_no_findings(self):
        report = AggregatedReport(findings=[], agent_statuses=[])
        assert _build_summary(report) == (
            "Review finished. Coverage not recorded. No findings in completed checks; review incomplete."
        )

    def test_with_findings(self):
        report = AggregatedReport(
            findings=[
                UnifiedFinding(agent="security", severity=Severity.HIGH, title="a", detail=""),
                UnifiedFinding(agent="quality", severity=Severity.MEDIUM, title="b", detail=""),
                UnifiedFinding(agent="quality", severity=Severity.MEDIUM, title="c", detail=""),
            ],
            agent_statuses=[
                AgentStatus(name="security", outcome=AgentOutcome.OK),
                AgentStatus(name="quality", outcome=AgentOutcome.OK),
                AgentStatus(name="test_gap", outcome=AgentOutcome.FAILED),
                AgentStatus(name="documentation", outcome=AgentOutcome.OK),
            ],
        )
        summary = _build_summary(report)
        assert "3 findings" in summary
        assert "1 failed. 3 not recorded." in summary

    def test_degraded_agent_does_not_count_as_succeeded(self):
        """A degraded agent produced no signal; it must not inflate the success count."""
        report = AggregatedReport(
            findings=[],
            agent_statuses=[
                AgentStatus(name="security", outcome=AgentOutcome.OK),
                AgentStatus(name="quality", outcome=AgentOutcome.DEGRADED),
                AgentStatus(name="test_gap", outcome=AgentOutcome.OK),
                AgentStatus(name="documentation", outcome=AgentOutcome.OK),
            ],
        )
        assert _build_summary(report) == (
            "Review finished. 0 of 4 agents with complete coverage. 4 not recorded. "
            "No findings in completed checks; review incomplete."
        )

        report.findings.append(
            UnifiedFinding(agent="security", severity=Severity.HIGH, title="a", detail="")
        )
        assert _build_summary(report).startswith(
            "Review finished. 0 of 4 agents with complete coverage. 4 not recorded."
        )


class TestSweepStaleReviews:
    def test_sweeps_stuck_reviews(self, db_session):
        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=1,
            head_sha="sha1",
        )
        review.status = "running"
        # Simulate old created_at
        review.created_at = datetime.now(timezone.utc) - timedelta(minutes=15)
        db_session.commit()

        swept = sweep_stale_reviews(db_session)
        assert swept == 1

        db_session.refresh(review)
        assert review.status == "failed"
        assert "timed out" in review.summary

    def test_does_not_sweep_recent_running(self, db_session):
        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=2,
            head_sha="sha2",
        )
        review.status = "running"
        review.created_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        db_session.commit()

        swept = sweep_stale_reviews(db_session)
        assert swept == 0

        db_session.refresh(review)
        assert review.status == "running"

    def test_does_not_sweep_completed(self, db_session):
        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=3,
            head_sha="sha3",
        )
        review.status = "completed"
        review.created_at = datetime.now(timezone.utc) - timedelta(minutes=20)
        db_session.commit()

        swept = sweep_stale_reviews(db_session)
        assert swept == 0

    def test_sweeps_multiple(self, db_session):
        for i in range(3):
            r = create_review(
                db_session,
                repo_full_name=f"owner/repo{i}",
                pr_number=i,
                head_sha=f"sha{i}",
            )
            r.status = "running"
            r.created_at = datetime.now(timezone.utc) - timedelta(minutes=12)
        db_session.commit()

        swept = sweep_stale_reviews(db_session)
        assert swept == 3


class TestRunReview:
    @patch("backend.services.review_service._post_pr_comment")
    @patch("backend.services.review_service.build_supervisor_graph")
    @patch("backend.services.review_service.checkout_pr")
    @patch("backend.services.review_service.get_settings")
    def test_successful_run(self, mock_settings, mock_checkout, mock_graph, mock_comment, db_session):
        from backend.config import get_settings

        settings = get_settings()
        for field in ("review_timeout_seconds", "llm_provider", "groq_model",
                      "gemini_model", "llm_tpm_limit", "review_provider_request_limit"):
            setattr(mock_settings.return_value, field, getattr(settings, field))
        mock_settings.return_value.require.return_value = "fake-token"

        # Mock workspace context manager
        mock_ctx = MagicMock()
        mock_ctx.path = "/tmp/workspace"
        mock_checkout.return_value.__enter__ = MagicMock(return_value=mock_ctx)
        mock_checkout.return_value.__exit__ = MagicMock(return_value=False)

        # Mock graph to return state with findings
        mock_graph.return_value.invoke.return_value = {
            "review_id": 1,
            "agent_notes": {
                "security": ["done"],
                "quality": ["done"],
                "test_gap": ["done"],
                "documentation": ["done"],
            },
            "triaged_findings": {
                "security": [],
            },
            "scanner_statuses": {},
            "quality_result": {},
            "test_gap_result": {},
            "doc_result": {},
            "raw_findings": {},
        }

        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=42,
            head_sha="abc123",
        )

        with patch("backend.services.review_service._get_changed_files", return_value=["app.py"]):
            with patch("backend.services.review_service._get_diff", return_value="diff content"), patch(
                "backend.services.review_service._resolve_review_revision", return_value=("a" * 40, "b" * 40),
            ):
                run_review(db_session, review.id)

        db_session.refresh(review)
        assert review.status == "completed"
        assert review.summary is not None
        mock_comment.assert_not_called()
        assert review.delivery_status == "pending"

    @patch("backend.services.review_service.checkout_pr")
    @patch("backend.services.review_service.get_settings")
    def test_failed_run_on_checkout_error(self, mock_settings, mock_checkout, db_session):
        from backend.config import get_settings

        settings = get_settings()
        for field in ("review_timeout_seconds", "llm_provider", "groq_model",
                      "gemini_model", "llm_tpm_limit"):
            setattr(mock_settings.return_value, field, getattr(settings, field))
        mock_settings.return_value.require.return_value = "fake-token"
        mock_checkout.side_effect = RuntimeError("clone failed")

        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=42,
            head_sha="abc123",
        )

        run_review(db_session, review.id)

        db_session.refresh(review)
        assert review.status == "failed"
        assert "RuntimeError" in review.summary

    def test_nonexistent_review(self, db_session):
        # Should not raise, just log
        run_review(db_session, 9999)


class TestReviewStateTransitions:
    @patch("backend.services.review_service._post_pr_comment")
    @patch("backend.services.review_service.build_supervisor_graph")
    @patch("backend.services.review_service.checkout_pr")
    @patch("backend.services.review_service.get_settings")
    def test_pending_to_running_to_completed(self, mock_settings, mock_checkout, mock_graph, mock_comment, db_session):
        from backend.config import get_settings

        settings = get_settings()
        for field in ("review_timeout_seconds", "llm_provider", "groq_model",
                      "gemini_model", "llm_tpm_limit", "review_provider_request_limit"):
            setattr(mock_settings.return_value, field, getattr(settings, field))
        mock_settings.return_value.require.return_value = "fake-token"
        mock_ctx = MagicMock()
        mock_ctx.path = "/tmp/ws"
        mock_checkout.return_value.__enter__ = MagicMock(return_value=mock_ctx)
        mock_checkout.return_value.__exit__ = MagicMock(return_value=False)
        mock_graph.return_value.invoke.return_value = {
            "review_id": 1,
            "agent_notes": {},
            "triaged_findings": {},
            "scanner_statuses": {},
            "quality_result": {},
            "test_gap_result": {},
            "doc_result": {},
            "raw_findings": {},
        }

        review = create_review(db_session, repo_full_name="o/r", pr_number=1, head_sha="s")
        assert review.status == "pending"

        with patch("backend.services.review_service._get_changed_files", return_value=[]):
            with patch("backend.services.review_service._get_diff", return_value=""), patch(
                "backend.services.review_service._resolve_review_revision", return_value=("a" * 40, "b" * 40),
            ):
                run_review(db_session, review.id)

        db_session.refresh(review)
        assert review.status == "completed"

    @patch("backend.services.review_service.checkout_pr")
    @patch("backend.services.review_service.get_settings")
    def test_pending_to_running_to_failed(self, mock_settings, mock_checkout, db_session):
        from backend.config import get_settings

        settings = get_settings()
        for field in ("review_timeout_seconds", "llm_provider", "groq_model",
                      "gemini_model", "llm_tpm_limit"):
            setattr(mock_settings.return_value, field, getattr(settings, field))
        mock_settings.return_value.require.return_value = "fake-token"
        mock_checkout.side_effect = Exception("timeout")

        review = create_review(db_session, repo_full_name="o/r", pr_number=1, head_sha="s")
        run_review(db_session, review.id)

        db_session.refresh(review)
        assert review.status == "failed"


class TestPersistAgentRuns:
    """Per-agent outcomes must be persisted, not left in ephemeral graph state.

    Regression coverage for the Session 6 fidelity bug: with nothing stored, the
    report endpoint rebuilt statuses from which agents happened to have findings,
    which dropped zero-finding agents and reported everything else as successful.
    """

    def _state(self, outcomes: dict[str, str], notes: dict[str, list[str]] | None = None):
        return {
            "agent_outcomes": outcomes,
            "agent_notes": notes or {},
        }

    def test_persists_one_row_per_agent_including_zero_finding_agents(self, db_session):
        from backend.agents.state import AgentOutcome
        from backend.agents.supervisor import AGENT_NAMES
        from backend.db.models import ReviewAgentRun
        from backend.services.report_builder import AgentStatus
        from backend.services.review_service import _persist_agent_runs

        review = create_review(
            db_session, repo_full_name="o/r", pr_number=1, head_sha="s"
        )
        report = AggregatedReport(
            findings=[
                UnifiedFinding(agent="security", severity=Severity.HIGH,
                               title="a", detail=""),
            ],
            agent_statuses=[
                AgentStatus(name="security", outcome=AgentOutcome.OK, finding_count=1),
                AgentStatus(name="quality", outcome=AgentOutcome.OK, finding_count=0),
                AgentStatus(name="test_gap", outcome=AgentOutcome.OK, finding_count=0),
                AgentStatus(name="documentation", outcome=AgentOutcome.OK,
                            finding_count=0),
            ],
        )
        state = self._state({name: "ok" for name in AGENT_NAMES})

        _persist_agent_runs(db_session, review, state, report)

        rows = db_session.query(ReviewAgentRun).filter_by(review_id=review.id).all()
        assert {r.agent for r in rows} == set(AGENT_NAMES)
        assert all(r.outcome == "ok" for r in rows)

    def test_persists_degraded_outcome_with_reason_and_notes(self, db_session):
        from backend.agents.state import AgentOutcome
        from backend.db.models import ReviewAgentRun
        from backend.services.report_builder import AgentStatus
        from backend.services.review_service import _persist_agent_runs

        review = create_review(
            db_session, repo_full_name="o/r", pr_number=2, head_sha="s"
        )
        report = AggregatedReport(
            findings=[],
            agent_statuses=[
                AgentStatus(name="security", outcome=AgentOutcome.OK, finding_count=0),
                AgentStatus(name="quality", outcome=AgentOutcome.DEGRADED,
                            finding_count=0,
                            error_message="No coding-standards context retrieved"),
                AgentStatus(name="test_gap", outcome=AgentOutcome.OK, finding_count=0),
                AgentStatus(name="documentation", outcome=AgentOutcome.OK,
                            finding_count=0),
            ],
        )
        state = self._state(
            {"security": "ok", "quality": "degraded", "test_gap": "ok",
             "documentation": "ok"},
            {"quality": ["No relevant coding-standards passages retrieved."]},
        )

        _persist_agent_runs(db_session, review, state, report)

        quality = (
            db_session.query(ReviewAgentRun)
            .filter_by(review_id=review.id, agent="quality")
            .one()
        )
        assert quality.outcome == "degraded"
        assert "No coding-standards context" in quality.failure_reason
        assert json.loads(quality.notes) == [
            "No relevant coding-standards passages retrieved."
        ]

        # A successful agent carries no failure reason.
        security = (
            db_session.query(ReviewAgentRun)
            .filter_by(review_id=review.id, agent="security")
            .one()
        )
        assert security.failure_reason is None

    def test_rerun_replaces_previous_rows(self, db_session):
        from backend.agents.state import AgentOutcome
        from backend.agents.supervisor import AGENT_NAMES
        from backend.db.models import ReviewAgentRun
        from backend.services.report_builder import AgentStatus
        from backend.services.review_service import _persist_agent_runs

        review = create_review(
            db_session, repo_full_name="o/r", pr_number=3, head_sha="s"
        )
        report = AggregatedReport(
            findings=[],
            agent_statuses=[
                AgentStatus(name=n, outcome=AgentOutcome.OK, finding_count=0)
                for n in AGENT_NAMES
            ],
        )

        _persist_agent_runs(db_session, review, self._state(
            {n: "ok" for n in AGENT_NAMES}), report)
        _persist_agent_runs(db_session, review, self._state(
            {**{n: "ok" for n in AGENT_NAMES}, "quality": "failed"}), report)

        rows = db_session.query(ReviewAgentRun).filter_by(review_id=review.id).all()
        assert len(rows) == len(AGENT_NAMES)
        quality = next(r for r in rows if r.agent == "quality")
        assert quality.outcome == "failed"


class TestCompletedAt:
    def test_waiting_review_remains_nonterminal(self, db_session):
        from sqlalchemy.exc import IntegrityError

        review = create_review(
            db_session, repo_full_name="o/r", pr_number=1, head_sha="s"
        )
        call_count = [0]
        original_commit = db_session.commit

        def mock_commit():
            call_count[0] += 1
            if call_count[0] == 1:
                raise IntegrityError("", {}, None)
            return original_commit()

        with patch.object(db_session, "commit", side_effect=mock_commit):
            with patch.object(db_session, "rollback"):
                with patch.object(db_session, "merge", return_value=review):
                    start_review(db_session, review)

        assert review.status == "pending"
        assert review.completed_at is None

    def test_stale_sweep_sets_completed_at(self, db_session):
        review = create_review(
            db_session, repo_full_name="o/r", pr_number=2, head_sha="s"
        )
        review.status = "running"
        review.created_at = datetime.now(timezone.utc) - timedelta(minutes=15)
        db_session.commit()

        assert sweep_stale_reviews(db_session) == 1

        db_session.refresh(review)
        assert review.status == "failed"
        assert review.completed_at is not None


class TestMultiCommitPRDiff:
    """Regression tests proving diff scoping covers arbitrary commit counts (3+)."""

    def _setup_multi_commit_repo(self, tmp_path):
        import os
        import subprocess

        repo_dir = str(tmp_path / "repo")
        os.makedirs(repo_dir, exist_ok=True)

        def git(*args):
            res = subprocess.run(
                ["git", *args],
                cwd=repo_dir,
                capture_output=True,
                text=True,
                check=True,
            )
            return res.stdout.strip()

        git("init", "-b", "main")
        git("config", "user.name", "Test User")
        git("config", "user.email", "test@example.com")

        # Initial commit on main (base)
        with open(os.path.join(repo_dir, "base.txt"), "w") as f:
            f.write("base\n")
        git("add", "base.txt")
        git("commit", "-m", "Initial commit")
        base_sha = git("rev-parse", "HEAD")

        # Feature branch with 4 separate commits (3+)
        git("checkout", "-b", "feature")

        for i in range(1, 5):
            fname = f"feature{i}.py"
            with open(os.path.join(repo_dir, fname), "w") as f:
                f.write(f"def func_{i}():\n    return {i}\n")
            git("add", fname)
            git("commit", "-m", f"Add commit {i}")

        head_sha = git("rev-parse", "HEAD")
        return repo_dir, base_sha, head_sha

    def test_multi_commit_pr_diff_and_changed_files_with_base_sha(self, tmp_path):
        from backend.services.review_service import _get_changed_files, _get_diff

        repo_dir, base_sha, head_sha = self._setup_multi_commit_repo(tmp_path)

        # Baseline: without base_sha (old HEAD~1 behavior), only the 4th commit is seen
        with pytest.raises(RuntimeError, match="merge base"):
            _get_changed_files(repo_dir)

        # Fix: with base_sha, all 4 commits are included
        changed = _get_changed_files(repo_dir, base_sha=base_sha)
        assert sorted(changed) == ["feature1.py", "feature2.py", "feature3.py", "feature4.py"]

        diff = _get_diff(repo_dir, base_sha=base_sha)
        assert "feature1.py" in diff
        assert "feature2.py" in diff
        assert "feature3.py" in diff
        assert "feature4.py" in diff

    def test_exact_revision_handles_rename_spaces_and_unicode(self, tmp_path):
        import subprocess
        from pathlib import Path
        from backend.agents._diff_utils import parse_diff_hunks
        from backend.services.review_service import _get_changed_files, _get_diff, _resolve_review_revision

        repo, _, base = self._setup_multi_commit_repo(tmp_path)

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

        renamed = "café rules.py"
        git("mv", "feature1.py", renamed)
        with (Path(repo) / renamed).open("a", encoding="utf-8") as out:
            out.write("# changed\n")
        git("add", "--", renamed)
        git("commit", "-m", "Rename and edit a file")
        head = git("rev-parse", "HEAD")
        assert _resolve_review_revision(repo, head, base) == (head, base)
        assert _get_changed_files(repo, merge_base=base, head_sha=head) == [renamed]
        diff = _get_diff(repo, merge_base=base, head_sha=head)
        assert parse_diff_hunks(diff, include_deletions=False) == {renamed: [(3, 3)]}
        with pytest.raises(RuntimeError, match="does not match"):
            _resolve_review_revision(repo, base, base)
    def test_multi_commit_pr_requires_recorded_base(self, tmp_path):
        from backend.services.review_service import _get_changed_files, _get_diff

        repo_dir, base_sha, head_sha = self._setup_multi_commit_repo(tmp_path)

        with pytest.raises(RuntimeError, match="merge base"):
            _get_changed_files(repo_dir, base_ref="main")
        with pytest.raises(RuntimeError, match="merge base"):
            _get_diff(repo_dir, base_ref="main")

    def test_empty_binary_deleted_and_shallow_git_scope(self, tmp_path):
        import subprocess
        from pathlib import Path
        from backend.agents._diff_utils import parse_diff_hunks
        from backend.services.review_service import _get_changed_files, _get_diff, _resolve_review_revision

        repo, _, head = self._setup_multi_commit_repo(tmp_path)
        root = Path(repo)
        assert _get_diff(repo, merge_base=head, head_sha=head) == ""
        (root / "feature1.py").unlink()
        (root / "binary.py").write_bytes(b"\0\xfc")
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-m", "Binary and deletion fixture"], cwd=repo, check=True)
        new_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
        assert set(_get_changed_files(repo, merge_base=head, head_sha=new_head)) == {"binary.py", "feature1.py"}
        diff = _get_diff(repo, merge_base=head, head_sha=new_head)
        assert "Binary files" in diff and "+++ /dev/null" in diff
        assert not parse_diff_hunks(diff, include_deletions=False)

        shallow = str(tmp_path / "shallow")
        subprocess.run(["git", "clone", "--depth=1", root.as_uri(), shallow], check=True)
        with pytest.raises(RuntimeError, match="merge base"):
            _resolve_review_revision(shallow, new_head, head)

    def test_oversized_diff_and_file_count_fail_closed(self, tmp_path):
        import subprocess
        from pathlib import Path
        from backend.services.review_service import _get_changed_files, _get_diff

        repo, _, head = self._setup_multi_commit_repo(tmp_path)
        for index in range(501):
            (Path(repo) / f"file-{index}.txt").write_text("x\n", encoding="utf-8")
        (Path(repo) / "large.txt").write_text("x" * (4 * 1024 * 1024), encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-m", "Oversized fixture"], cwd=repo, check=True)
        with pytest.raises(RuntimeError, match="file count"):
            _get_changed_files(repo, merge_base=head)
        with pytest.raises(RuntimeError, match="Cannot read PR diff"):
            _get_diff(repo, merge_base=head)

    def test_fork_pr_diff_and_changed_files(self, tmp_path):
        from backend.services.review_service import _get_changed_files, _get_diff

        repo_dir, base_sha, head_sha = self._setup_multi_commit_repo(tmp_path)

        # In a fork PR, the PR is based on base_sha from upstream main, but with head_sha on fork.
        # Direct base_sha matching should find all 4 changed files across the fork commits.
        fork_changed = _get_changed_files(repo_dir, base_sha=base_sha, base_ref="main")
        assert sorted(fork_changed) == ["feature1.py", "feature2.py", "feature3.py", "feature4.py"]

        fork_diff = _get_diff(repo_dir, base_sha=base_sha, base_ref="main")
        assert "feature1.py" in fork_diff
        assert "feature4.py" in fork_diff

        with pytest.raises(RuntimeError, match="merge base"):
            _get_changed_files(repo_dir, base_sha="deadbeef" * 5, base_ref="main")

    def test_create_review_stores_base_sha_and_base_ref(self, db_session):
        review = create_review(
            db_session,
            repo_full_name="owner/repo",
            pr_number=99,
            head_sha="head123",
            base_sha="base456",
            base_ref="main",
        )
        assert review.base_sha == "base456"
        assert review.base_ref == "main"

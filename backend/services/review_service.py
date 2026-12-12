"""Review service — orchestrates a full review run.

Owns the lifecycle: DB row creation → workspace checkout → graph invocation →
finding persistence → PR comment posting → cleanup. Handles timeouts, partial
failures, and the concurrent-review guard (via Postgres partial unique index).

Session 6 additions: per-agent run outcomes and the terminal-state timestamp are
persisted, so the dashboard can report honest agent status after the fact rather
than re-deriving it (badly) from which agents happen to have findings.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
from time import monotonic
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from backend.agents.state import AgentOutcome, PRMetadata, ReviewState
from backend.agents.supervisor import AGENT_NAMES, build_supervisor_graph
from backend.config import get_settings
from backend.db.models import Finding, Review, ReviewAgentRun, Installation, User
from backend.services.report_builder import (
    AggregatedReport,
    UnifiedFinding,
    aggregate,
    coverage_headline,
    format_pr_comment,
    no_findings_text,
)
from backend.tools.workspace import checkout_pr

if TYPE_CHECKING:
    from backend.rag.pinecone_store import StandardsReader

logger = logging.getLogger(__name__)

REVIEW_TIMEOUT_SECONDS = 300
STALE_REVIEW_THRESHOLD_MINUTES = 10
STALE_REVIEW_CHECK_INTERVAL_SECONDS = 120

# Global lock to serialize AI token quota usage.
_review_run_lock = threading.Lock()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ManualReviewConflict(ValueError):
    pass


def find_manual_review(db, *, requested_by, installation_id, repo_id, manual_request_key, pr_number):
    existing = db.query(Review).filter_by(
        requested_by=requested_by, installation_id=installation_id, repo_id=repo_id,
        manual_request_key=manual_request_key, executor="local",
    ).one_or_none()
    if existing is not None and existing.pr_number != pr_number:
        raise ManualReviewConflict("This operation key already belongs to another pull request.")
    return existing


def create_review(
    db: Session,
    *,
    repo_full_name: str,
    pr_number: int,
    head_sha: str,
    is_fork: bool = False,
    installation_id: int | None = None,
    base_sha: str | None = None,
    base_ref: str | None = None,
    delivery_id: str | None = None,
    requested_by: int | None = None,
    repo_id: int | None = None,
    manual_request_key: str | None = None,
) -> Review:
    """Create a new Review row in 'pending' state."""
    if manual_request_key is not None and (
        not requested_by or not installation_id or not repo_id or delivery_id is not None
    ):
        raise ValueError("Manual review operation identity is incomplete.")
    review = Review(
        manual_request_key=manual_request_key,
        repo_full_name=repo_full_name,
        repo_id=repo_id,
        pr_number=pr_number,
        commit_sha=head_sha,
        base_sha=base_sha,
        base_ref=base_ref,
        status="pending",
        is_fork=is_fork,
        installation_id=installation_id,
        delivery_id=delivery_id,
        requested_by=requested_by,
    )
    db.add(review)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if manual_request_key is not None:
            existing = find_manual_review(
                db, requested_by=requested_by, installation_id=installation_id, repo_id=repo_id,
                manual_request_key=manual_request_key, pr_number=pr_number,
            )
            if existing is not None:
                return existing
        if delivery_id:
            existing = db.query(Review).filter_by(delivery_id=delivery_id).first()
            if existing:
                return existing
        raise
    db.refresh(review)
    return review


def start_review(db: Session, review: Review) -> bool:
    """Transition review to 'running'. Returns False if another is already running.

    The partial unique index on (repo_full_name, pr_number) WHERE status='running'
    guarantees atomicity — IntegrityError means another review is already running.
    """
    review.status = "running"
    review.started_at = _utcnow()
    review.heartbeat_at = _utcnow()
    review.attempt = (review.attempt or 0) + 1
    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        review.status = "pending"
        review.summary = "Waiting for the running review of this PR."
        # Retain the queued request for a later worker attempt.
        review.completed_at = None
        db.merge(review)
        db.commit()
        return False


def run_review(
    db: Session, review_id: int, *, installation_id: int | None = None,
    standards_reader: StandardsReader | None = None,
) -> None:
    """Execute a full review run (blocking). Called from a background task."""
    review = db.get(Review, review_id)
    if review is None:
        logger.error("Review %d not found in DB", review_id)
        return
    if review.executor == "hosted":
        return

    if get_settings().review_provider_request_limit is not None and review.attempt:
        if review.status == "pending":
            review.status = "failed"
            review.completed_at = _utcnow()
            review.summary = "The single budgeted review attempt has already been used."
            db.commit()
        return

    if not start_review(db, review):
        logger.info(
            "Review %d skipped: another review is running for %s#%d",
            review_id,
            review.repo_full_name,
            review.pr_number,
        )
        return

    try:
        options = {"standards_reader": standards_reader} if standards_reader is not None else {}
        _run_review_body(db, review, installation_id=installation_id or review.installation_id, **options)
    except Exception as exc:
        logger.exception("Review %d failed", review_id)
        db.rollback()
        review = db.get(Review, review_id)
        review.status = "failed"
        review.summary = f"Review failed ({type(exc).__name__}). See server logs."
        review.completed_at = _utcnow()
        db.commit()


def _run_review_body(db, review, *, installation_id=None, standards_reader: StandardsReader | None = None):
    review_id = review.id
    timeout = get_settings().review_timeout_seconds
    analysis_deadline = monotonic() + timeout - min(120, timeout / 4)
    if installation_id:
        if not review.repo_id:
            raise RuntimeError("Historical review repository identity is unresolved.")
        inst = db.get(Installation, installation_id)
        if inst and (inst.suspended_at or inst.uninstalled_at):
            raise RuntimeError("Installation is inactive.")
        if standards_reader is not None and not review.standards_version and review.attempt == 1:
            review.standards_version = inst.pinecone_standards_version if inst else None
        elif standards_reader is None and not review.standards_version:
            review.standards_version = inst.standards_version if inst else None
    if standards_reader is None and not review.standards_version:
        from backend.rag.ingest import resolve_active_collection
        review.standards_version = resolve_active_collection()
    db.commit()
    # Manual work is authorized as the requesting user, automated work as the app.
    if review.requested_by:
        from backend.services.authorization import user_token, require_repo
        user = db.get(User, review.requested_by)
        if user is None:
            raise RuntimeError("Requesting user no longer exists.")
        require_repo(user, installation_id, review.repo_full_name, write=True, repo_id=review.repo_id)
        github_token = user_token(user)
    if installation_id is not None:
        from backend.tools.github_app import get_installation_github, get_installation_token
        if not review.requested_by:
            repository = get_installation_github(installation_id, retry=0).get_repo(review.repo_id)
            if repository.id != review.repo_id or repository.full_name != review.repo_full_name:
                raise RuntimeError("The recorded repository no longer matches this installation.")
            github_token = get_installation_token(installation_id)
    elif not review.requested_by:
        settings = get_settings()
        if not settings.legacy_pat_enabled:
            raise RuntimeError("Legacy PAT reviews are disabled.")
        github_token = settings.require("github_token")

    checkout_kwargs: dict[str, Any] = {}
    if review.base_sha:
        checkout_kwargs["base_sha"] = review.base_sha
    if review.base_ref:
        checkout_kwargs["base_ref"] = review.base_ref

    try:
        from backend.services.progress import recorder
        progress = recorder(db.get_bind(), review.id, review.attempt)
        logger.info("review=%s phase=checkout input repo=%r pr=%s base=%r head=%r attempt=%s",
                    review_id, review.repo_full_name, review.pr_number, review.base_sha, review.commit_sha, review.attempt)
        progress("checkout", "started")
        with checkout_pr(
            review.repo_full_name,
            review.commit_sha or "",
            github_token,
            **checkout_kwargs,
        ) as workspace_ctx:
            progress("checkout", "ok")
            logger.info("review=%s phase=checkout output workspace_ready=True", review_id)
            logger.info("Review %d waiting for global review lock", review_id)
            with _review_run_lock:
                logger.info("Review %d acquired global review lock", review_id)
                options = {"standards_reader": standards_reader} if standards_reader is not None else {}
                _execute_graph_and_persist(
                    db, review, workspace_ctx.path,
                    installation_id=installation_id, analysis_deadline=analysis_deadline, **options,
                )
    except Exception as exc:
        logger.exception("Review %d failed: %s", review_id, exc)
        db.rollback()
        review.status = "failed"
        review.summary = f"Review failed ({type(exc).__name__}). See server logs."
        review.completed_at = _utcnow()
        db.commit()


def _execute_graph_and_persist(
    db: Session,
    review: Review,
    workspace_path: str,
    *,
    installation_id: int | None = None,
    analysis_deadline: float | None = None,
    standards_reader: StandardsReader | None = None,
) -> None:
    """Invoke the supervisor graph and persist results."""
    head_sha, merge_base = _resolve_review_revision(workspace_path, review.commit_sha, review.base_sha)
    if review.merge_base_sha is not None and review.merge_base_sha != merge_base:
        raise RuntimeError("The resolved PR scope changed after the first analysis attempt.")
    review.merge_base_sha = merge_base
    db.commit()
    changed_files = _get_changed_files(
        workspace_path,
        merge_base=merge_base, head_sha=head_sha,
    )
    pr_metadata = PRMetadata(
        repo_full_name=review.repo_full_name,
        pr_number=review.pr_number,
        head_sha=review.commit_sha or "",
        changed_files=changed_files,
    )

    diff = _get_diff(
        workspace_path,
        merge_base=merge_base, head_sha=head_sha,
    )
    from backend.agents._diff_utils import parse_diff_hunks

    hunks = parse_diff_hunks(diff)
    scope_exclusions = [path for path in changed_files if not hunks.get(path)]

    logger.info("review=%s phase=diff output changed_files=%r diff_chars=%d standards=%r",
                review.id, changed_files, len(diff), review.standards_version)
    initial_state: ReviewState = {
        "review_id": review.id,
        "pr": pr_metadata,
        "diff": diff,
        "workspace_path": workspace_path,
        "installation_id": installation_id,
        "scope_exclusions": scope_exclusions,
        "standards_version": review.standards_version,
        "raw_findings": {},
        "triaged_findings": {},
        "scanner_statuses": {},
        "agent_notes": {},
        "quality_result": {},
        "test_gap_result": {},
        "doc_result": {},
        "agent_outcomes": {},
    }

    from backend.services.progress import recorder
    progress = recorder(db.get_bind(), review.id, review.attempt or 0)
    # Release the read transaction before parallel progress writers start.
    db.commit()
    progress("analysis", "started")
    from backend.services.agent_checkpoints import AgentCheckpoints, validation_fingerprint
    settings = get_settings()
    identity = ["agent-correctness-v6-source-policy", validation_fingerprint(), installation_id, review.repo_full_name, review.commit_sha,
                review.base_sha, merge_base, review.standards_version, diff, settings.llm_provider,
                settings.groq_model, settings.gemini_model, settings.llm_tpm_limit,
                bool(settings.llm_repository_source_allowed(installation_id))]
    if standards_reader is not None:
        reader_type = type(standards_reader)
        identity.append(f"{reader_type.__module__}.{reader_type.__qualname__}")
    if settings.review_provider_request_limit is not None:
        identity.append(settings.review_provider_request_limit)
    fingerprint = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    checkpoints = AgentCheckpoints(db.get_bind(), review.id, fingerprint)
    options = {"standards_reader": standards_reader} if standards_reader is not None else {}
    graph = build_supervisor_graph(progress=progress, analysis_deadline=analysis_deadline,
                                   checkpoints=checkpoints, provider_request_limit=settings.review_provider_request_limit,
                                   **options)
    final_state = graph.invoke(initial_state)
    logger.info("review=%s phase=aggregation input outcomes=%s", review.id, final_state.get("agent_outcomes"))
    progress("aggregation", "started")
    report = aggregate(final_state)
    logger.info("review=%s phase=aggregation output findings=%d", review.id, len(report.findings))
    _persist_findings(db, review, report)
    _persist_agent_runs(db, review, final_state, report)

    comment_md = format_pr_comment(
        report,
        pr_number=review.pr_number,
        commit_sha=review.commit_sha or "",
        merge_base_sha=review.merge_base_sha,
    )
    review.report_markdown = comment_md
    review.delivery_status = "pending"

    review.status = "completed"
    review.summary = _build_summary(report)
    review.completed_at = _utcnow()
    from backend.db.models import ReviewProgress
    db.add(ReviewProgress(review_id=review.id, attempt=review.attempt or 0,
        stage="aggregation", status="ok"))
    db.commit()
    logger.info("review=%s phase=persistence output status=completed findings=%d report_chars=%d delivery=pending",
                review.id, len(report.findings), len(comment_md))


def _persist_findings(db: Session, review: Review, report: AggregatedReport) -> None:
    """Batch-insert Finding rows for all unified findings."""
    db.query(Finding).filter_by(review_id=review.id).delete(synchronize_session=False)
    for uf in report.findings:
        finding = Finding(
            review_id=review.id,
            agent=uf.agent,
            severity=uf.severity.value,
            title=uf.title,
            detail=uf.detail,
            file_path=uf.file_path,
            line=uf.line,
            fix_data=json.dumps(uf.fix_data) if uf.fix_data else None,
            evidence=json.dumps(uf.evidence) if uf.evidence else None,
        )
        db.add(finding)
    db.flush()


def _serialize_scanner_statuses(statuses: object) -> str | None:
    """JSON-encode per-scanner outcomes, tolerating dataclasses or plain dicts."""
    from dataclasses import asdict, is_dataclass

    if not statuses:
        return None
    encoded = []
    for status in statuses:  # type: ignore[union-attr]
        encoded.append(asdict(status) if is_dataclass(status) else dict(status))
    return json.dumps(encoded)


def _persist_agent_runs(
    db: Session,
    review: Review,
    state: ReviewState,
    report: AggregatedReport,
) -> None:
    """Persist one row per specialist agent describing how its run went.

    The outcome comes from the graph's structured ``agent_outcomes`` slice, which is
    the single source of truth for whether an agent ran (never inferred from note
    text or from a finding count, both of which are ambiguous).
    """
    outcomes = state.get("agent_outcomes", {}) or {}
    notes_by_agent = state.get("agent_notes", {}) or {}
    scanners_by_agent = state.get("scanner_statuses", {}) or {}
    status_by_agent = {s.name: s for s in report.agent_statuses}

    # Idempotent: a re-run of the same Review row replaces its previous records.
    # The delete must be flushed before the new inserts, otherwise both land in one
    # flush and the (review_id, agent) unique constraint rejects the second write.
    db.query(ReviewAgentRun).filter(ReviewAgentRun.review_id == review.id).delete(
        synchronize_session=False
    )
    db.flush()

    for agent_name in AGENT_NAMES:
        outcome = AgentOutcome.coerce(outcomes.get(agent_name, AgentOutcome.UNKNOWN.value))
        status = status_by_agent.get(agent_name)
        notes = notes_by_agent.get(agent_name) or []
        db.add(
            ReviewAgentRun(
                review_id=review.id,
                agent=agent_name,
                outcome=outcome.value,
                finding_count=(
                    status.finding_count
                    if status is not None
                    else sum(1 for f in report.findings if f.agent == agent_name)
                ),
                failure_reason=(
                    status.error_message
                    if status is not None and outcome is not AgentOutcome.OK
                    else None
                ),
                notes=json.dumps(list(notes)) if notes else None,
                scanner_statuses=_serialize_scanner_statuses(
                    scanners_by_agent.get(agent_name)
                ),
                coverage=json.dumps(state["agent_coverage"][agent_name]) if agent_name in state.get("agent_coverage", {}) else None,
                raw_findings=json.dumps([f.to_prompt_dict() for f in state.get("raw_findings", {}).get(agent_name, [])]),
            )
        )

    db.flush()
    logger.info(
        "Persisted %d agent run record(s) for review %d: %s",
        len(AGENT_NAMES),
        review.id,
        {
            name: AgentOutcome.coerce(
                outcomes.get(name, AgentOutcome.OK.value)
            ).value
            for name in AGENT_NAMES
        },
    )


def _build_summary(report: AggregatedReport) -> str:
    """Short text summary for the Review.summary column."""
    headline = coverage_headline(report)
    total = len(report.findings)
    if total == 0:
        return f"{headline} {no_findings_text(report)}"
    by_sev: dict[str, int] = {}
    for f in report.findings:
        by_sev[f.severity.value] = by_sev.get(f.severity.value, 0) + 1
    parts = [f"{c} {s}" for s, c in by_sev.items()]
    return f"{headline} {total} findings ({', '.join(parts)})."


class StaleDeliveryError(Exception):
    """The pull request has moved beyond the reviewed revision."""


class PublicationConflictError(RuntimeError):
    """Existing publication evidence conflicts with the saved report."""


def _publication_client(review: Review, installation_id: int | None):
    from backend.services.authorization import require_repo
    from backend.tools.github_app import get_installation_github, get_integration

    db = object_session(review)
    stored_id = review.installation_id
    if db is None or stored_id is None or (installation_id is not None and installation_id != stored_id):
        raise ValueError("Review has no matching installation context.")
    installation = db.get(Installation, stored_id)
    if installation is None or installation.uninstalled_at or installation.suspended_at:
        raise ValueError("Review installation is unavailable.")
    parts = review.repo_full_name.split("/")
    if len(parts) != 2 or not all(parts) or not review.pr_number or not review.commit_sha or not review.repo_id:
        raise ValueError("Review has incomplete pull request context.")
    if review.requested_by is not None:
        user = db.get(User, review.requested_by)
        if user is None:
            raise ValueError("Review requester is unavailable.")
        require_repo(user, stored_id, review.repo_full_name, write=True, repo_id=review.repo_id)

    remote = get_integration().get_repo_installation(*parts)
    if remote.id != stored_id or remote.suspended_at or not remote.app_slug:
        raise ValueError("Repository does not have the expected active App installation.")
    # Each uncertain write must be reconciled by the worker before another POST.
    return get_installation_github(stored_id, retry=0), f"{remote.app_slug}[bot]"


def _post_pr_comment(
    review: Review,
    comment_md: str,
    *,
    installation_id: int | None = None,
) -> None:
    """Publish or reconcile the persisted PR report using the installation bot."""
    if review.id is None or review.status != "completed" or not comment_md or review.report_markdown != comment_md:
        raise ValueError("A completed review with its saved report is required.")
    gh, bot = _publication_client(review, installation_id)
    repo = gh.get_repo(review.repo_id if review.repo_id is not None else review.repo_full_name)
    pr = repo.get_pull(review.pr_number)
    marker = f"<!-- codeguardian-review:{review.id} -->"
    body = marker + "\n" + comment_md
    matches = [
        comment for comment in pr.get_issue_comments()
        if marker in (comment.body or "") or str(comment.id) == review.comment_id
    ]
    if len(matches) > 1:
        raise PublicationConflictError("Multiple comments match the review marker or saved comment ID.")
    if matches:
        comment = matches[0]
    else:
        if review.comment_id is not None:
            raise PublicationConflictError("The saved comment ID is missing from the pull request.")
        if pr.head.sha != review.commit_sha:
            raise StaleDeliveryError("The PR head changed after this review.")
        comment = pr.create_issue_comment(body)
    if (
        comment.id is None
        or (review.comment_id is not None and str(comment.id) != review.comment_id)
        or comment.body != body
        or comment.user is None
        or comment.user.type != "Bot"
        or (comment.user.login or "").casefold() != bot.casefold()
    ):
        raise PublicationConflictError("Comment ID, author, marker or body conflicts with the saved report.")
    review.comment_id = str(comment.id)
    logger.info("Confirmed PR comment on %s#%d", review.repo_full_name, review.pr_number)


def deliver_report(db: Session, review: Review) -> None:
    if review.executor == "hosted" or review.status != "completed" or not review.report_markdown:
        return
    if review.delivery_status == "posted":
        return
    review.delivery_attempts = (review.delivery_attempts or 0) + 1
    review.delivery_status = "failed"
    review.delivery_error = "Previous GitHub delivery attempt was not confirmed."
    review.delivery_retry_at = (
        _utcnow() + timedelta(seconds=30 * 2 ** (review.delivery_attempts - 1))
        if review.delivery_attempts < 3 else None
    )
    db.commit()
    try:
        logger.info("review=%s phase=delivery input attempt=%s report_chars=%d", review.id,
                    review.delivery_attempts, len(review.report_markdown or ""))
        _post_pr_comment(review, review.report_markdown or "", installation_id=review.installation_id)
        review.delivery_status = "posted"
        review.delivery_retry_at = None
        review.delivery_error = None
    except StaleDeliveryError:
        review.delivery_retry_at = None
        review.delivery_status = "failed"
        review.delivery_error = "GitHub delivery skipped because the PR head changed."
    except PublicationConflictError as exc:
        review.delivery_retry_at = None
        review.delivery_status = "failed"
        review.delivery_error = str(exc)
    except Exception as exc:
        review.delivery_status = "failed"
        review.delivery_error = f"GitHub delivery failed ({type(exc).__name__})."
    db.commit()
    logger.info("review=%s phase=delivery output status=%s comment_id=%r error=%r",
                review.id, review.delivery_status, review.comment_id, review.delivery_error)


def _run_git_diff(workspace_path: str, args: list[str], what: str) -> str | None:
    """Run a git command in the workspace, returning stdout or ``None`` on failure.

    A non-zero exit is logged at error level rather than swallowed: an empty diff
    starves the Quality / Test-Gap / Documentation agents, so it must never look
    like a legitimately empty result (see ``RULES.md`` #9).
    """
    import subprocess
    import tempfile

    try:
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(
                ["git", *args], cwd=workspace_path, stdout=output,
                stderr=subprocess.DEVNULL, timeout=30,
            )
            output.seek(0)
            data = output.read(4 * 1024 * 1024 + 1)
            if len(data) > 4 * 1024 * 1024:
                raise RuntimeError("Git output exceeds the analysis limit.")
            stdout = data.decode("utf-8")
    except Exception as exc:  # noqa: BLE001 - surfaced below, never silent
        logger.error("Could not get %s (%s).", what, type(exc).__name__)
        return None

    if result.returncode != 0:
        logger.error("Could not get %s: Git exited %d.", what, result.returncode)
        return None

    return stdout


def _resolve_base_target(
    workspace_path: str,
    base_sha: str | None = None,
    base_ref: str | None = None,
    *,
    head_sha: str = "HEAD",
) -> str:
    """Resolve the base commit target to diff HEAD against.

    Use the recorded base commit. A branch tip can move after admission and
    cannot establish the scope of an already queued review.
    """
    if base_sha and re.fullmatch(r"[0-9a-f]{40}", base_sha):
        check = _run_git_diff(workspace_path, ["cat-file", "-t", base_sha], "check base_sha")
        if check and check.strip() == "commit":
            mb = _run_git_diff(workspace_path, ["merge-base", "--all", base_sha, head_sha], "merge-base")
            if mb and re.fullmatch(r"[0-9a-f]{40}", mb.strip()):
                return mb.strip()

    raise RuntimeError("Cannot determine the PR merge base; review input is unavailable.")


def _resolve_review_revision(workspace_path, recorded_head, recorded_base) -> tuple[str, str]:
    actual_head = _run_git_diff(workspace_path, ["rev-parse", "--verify", "HEAD"], "review head")
    if not recorded_head or not re.fullmatch(r"[0-9a-f]{40}", recorded_head):
        raise RuntimeError("The recorded PR head is unavailable.")
    if not actual_head or actual_head.strip() != recorded_head:
        raise RuntimeError("The checkout does not match the recorded PR head.")
    return recorded_head, _resolve_base_target(workspace_path, recorded_base, head_sha=recorded_head)


def _get_changed_files(
    workspace_path: str,
    base_sha: str | None = None,
    base_ref: str | None = None,
    *,
    merge_base: str | None = None,
    head_sha: str = "HEAD",
) -> list[str]:
    """Get list of changed files from the workspace (via git diff --name-only)."""
    base_target = merge_base or _resolve_base_target(workspace_path, base_sha, base_ref, head_sha=head_sha)
    out = _run_git_diff(
        workspace_path, ["diff", "--name-only", "--find-renames", "-z", base_target, head_sha, "--"], "changed files"
    )
    if out is None:
        raise RuntimeError("Cannot read PR changed files.")
    paths = [f for f in out.split("\0") if f]
    if len(paths) > 500:
        raise RuntimeError("PR file count exceeds the analysis limit.")
    return paths


def _get_diff(
    workspace_path: str,
    base_sha: str | None = None,
    base_ref: str | None = None,
    *,
    merge_base: str | None = None,
    head_sha: str = "HEAD",
) -> str:
    """Get unified diff from the workspace."""
    base_target = merge_base or _resolve_base_target(workspace_path, base_sha, base_ref, head_sha=head_sha)
    out = _run_git_diff(workspace_path, [
        "-c", "core.quotepath=false", "diff", "--find-renames", "--no-ext-diff", "--no-textconv", base_target, head_sha, "--",
    ], "diff")
    if out is None:
        raise RuntimeError("Cannot read PR diff.")
    if out and not out.startswith("diff --git "):
        raise RuntimeError("Git returned an invalid PR diff.")
    return out


def sweep_stale_reviews(db: Session) -> int:
    """Mark reviews stuck in 'running' past the threshold as 'failed'.

    Returns the number of reviews swept.
    """
    threshold = datetime.now(timezone.utc) - timedelta(minutes=STALE_REVIEW_THRESHOLD_MINUTES)
    stale_reviews = (
        db.query(Review)
        .filter(Review.status == "running", Review.executor == "local", Review.created_at < threshold)
        .all()
    )

    count = 0
    for review in stale_reviews:
        logger.warning(
            "Sweeping stale review %d (%s#%d) — stuck in 'running' since %s",
            review.id,
            review.repo_full_name,
            review.pr_number,
            review.created_at,
        )
        review.status = "failed"
        review.summary = (
            "Review timed out (stuck in running state for "
            f">{STALE_REVIEW_THRESHOLD_MINUTES} minutes). This may indicate the "
            "process crashed mid-review. Re-trigger by pushing a new commit."
        )
        review.completed_at = _utcnow()
        count += 1

    if count:
        db.commit()
    return count


async def periodic_stale_review_sweep(get_db_session) -> None:
    """Async background loop that sweeps stale reviews every N seconds.

    Started on FastAPI lifespan startup. Runs until cancelled.
    """
    logger.info("Stale review sweep started (interval=%ds)", STALE_REVIEW_CHECK_INTERVAL_SECONDS)
    while True:
        try:
            db = get_db_session()
            try:
                swept = sweep_stale_reviews(db)
                if swept:
                    logger.info("Stale review sweep: marked %d reviews as failed", swept)
            finally:
                db.close()
        except Exception as exc:
            logger.error("Stale review sweep error: %s", exc)

        await asyncio.sleep(STALE_REVIEW_CHECK_INTERVAL_SECONDS)

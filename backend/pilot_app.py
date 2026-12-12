"""Optional, separately configured FastAPI entry point for the synthetic pilot."""

import hmac
import logging
import os
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from alembic.util import CommandError
from sqlalchemy import func, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from backend.db.database import schema_is_current
from backend.db.models import Installation, Review, ReviewOutbox
from backend.services import hosted_dispatch as dispatch
from backend.services.hosted_pilot import (
    BASE_SHA,
    INSTALLATION_ID,
    PILOT_REPOSITORY,
    PilotConfigurationError,
    REPO_ID,
    configured_snapshot,
    fixture_snapshot,
    PILOT_FIXTURE_NUMBERS,
    pilot_enabled,
    pilot_sessions,
    recover_pilot,
)
from backend.services.review_outbox import enqueue_hosted_review

_PILOT_ACCOUNT = "codeguardian-synthetic-fixture"
logger = logging.getLogger(__name__)
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(PilotConfigurationError)
@app.exception_handler(SQLAlchemyError)
async def unavailable_database(_request, exc):
    logger.warning("Pilot database operation failed (%s).", type(exc).__name__)
    return JSONResponse({"detail": "Pilot database is unavailable."}, status_code=503)


def require_operator(authorization: Annotated[str, Header()] = "") -> None:
    token = os.environ.get("HOSTED_PILOT_TOKEN", "")
    if not pilot_enabled() or len(token) < 32:
        raise HTTPException(503, "Synthetic pilot is disabled.")
    if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Pilot operator credentials required.")


@app.get("/pilot/ready", dependencies=[Depends(require_operator)])
def pilot_ready():
    """Check configuration and schema without publishing traffic or creating guests."""
    checks = {"snapshot_configuration": "ok" if configured_snapshot() else "unavailable"}
    try:
        with pilot_sessions().begin() as db:
            current = schema_is_current(db)
        checks["database_schema"] = "ok" if current else "mismatch"
    except (RuntimeError, SQLAlchemyError, CommandError):
        checks["database_schema"] = "unavailable"
    ready = all(status == "ok" for status in checks.values())
    return JSONResponse({"ready": ready, "checks": checks}, status_code=200 if ready else 503)


@app.post("/pilot/fixtures/{fixture}", dependencies=[Depends(require_operator)], status_code=202)
def admit_fixture(fixture: Literal["clean", "finding"], idempotency_key: Annotated[UUID, Header()]):
    if configured_snapshot() is None:
        raise HTTPException(503, "Trusted Bandit snapshot is unavailable.")
    sessions = pilot_sessions()
    snapshot = fixture_snapshot(fixture)
    with sessions.begin() as db:
        db.execute(insert(Installation).values(
            id=INSTALLATION_ID, account_login=_PILOT_ACCOUNT,
        ).on_conflict_do_nothing())
        installation = db.scalar(select(Installation).where(Installation.id == INSTALLATION_ID).with_for_update())
        if installation.account_login != _PILOT_ACCOUNT:
            raise HTTPException(503, "The synthetic installation identity is unavailable.")
        key = str(idempotency_key)
        existing = db.scalar(select(Review.id).filter_by(
            installation_id=INSTALLATION_ID, repo_id=REPO_ID, request_key=key,
        ))
        fixture_number = PILOT_FIXTURE_NUMBERS[fixture]
        if existing is None and db.scalar(select(Review.id).where(
            Review.installation_id == INSTALLATION_ID, Review.repo_id == REPO_ID,
            Review.executor == "hosted", Review.pr_number == fixture_number,
        ).limit(1)) is not None:
            raise HTTPException(429, "This fixture's initial pilot operation already exists.")
        try:
            review_id, event_id = enqueue_hosted_review(
                db, installation_id=INSTALLATION_ID, repo_id=REPO_ID,
                repo_full_name="codeguardian/synthetic-fixture", pr_number=fixture_number,
                head_sha=snapshot.head_sha, base_sha=BASE_SHA, request_key=key,
            )
        except ValueError:
            raise HTTPException(409, "Idempotency key already belongs to another fixture.") from None
    logger.info("pilot admission review_id=%s event_id=%s", review_id, event_id)
    return {"review_id": review_id, "event_id": event_id}


@app.post("/pilot/reconcile", dependencies=[Depends(require_operator)])
async def reconcile_pilot():
    counts = await recover_pilot(pilot_sessions())
    logger.info("pilot reconciliation recovered=%(recovered)s published=%(published)s cleaned=%(cleaned)s", counts)
    return counts


@app.get("/pilot/status", dependencies=[Depends(require_operator)])
def pilot_status():
    sessions = pilot_sessions()
    scoped = (Review.installation_id == INSTALLATION_ID, Review.repo_id == REPO_ID, Review.executor == "hosted")
    fixture = Review.pr_number.in_(PILOT_FIXTURE_NUMBERS.values())
    active = Review.status.in_(("pending", "running"))
    spent = Review.attempt > 0
    reviews = select(
        func.count().filter(active).label("active"),
        func.min(Review.created_at).filter(active).label("oldest_active_at"),
        func.count(func.distinct(Review.pr_number)).filter(fixture, spent).label("reserved"),
        func.count().filter(Review.status == "completed").label("completed"),
        func.count().filter(Review.status == "failed").label("failed"),
        func.count().filter(spent, Review.status.in_(("failed", "skipped"))).label("terminal_spent"),
    ).where(*scoped).subquery()

    # Unadmitted fixtures and unique pending, unspent fixtures can still run.
    unavailable = select(Review.pr_number).where(*scoped, fixture).group_by(Review.pr_number).having(
        (func.count() != 1) | (func.count().filter(Review.status == "pending", Review.attempt == 0) != 1),
    ).subquery()
    tracked = ReviewOutbox.sandbox_name.is_not(None)
    outbox = select(
        func.count().filter(tracked).label("pending_guest_cleanup"),
        func.count().filter(tracked, Review.hosted_evidence.is_(None)).label("creation_unconfirmed"),
        func.count().filter(
            Review.dispatch_generation == ReviewOutbox.generation,
            ReviewOutbox.publish_failure.in_(dispatch.RATE_LIMITED_PUBLICATION),
        ).label("queue_rate_limited"),
    ).select_from(ReviewOutbox).join(Review).where(*scoped).subquery()

    budget = len(PILOT_FIXTURE_NUMBERS)
    # Separate aggregates avoid multiplying reviews by outbox generations.
    statement = select(
        *reviews.c, *outbox.c,
        (budget - select(func.count()).select_from(unavailable).scalar_subquery()).label("executable_remaining"),
    ).select_from(reviews.join(outbox, true()))
    with sessions.begin() as db:
        status = dict(db.execute(statement).mappings().one())
    return {**status, "execution_budget": budget, "remaining": budget - status["reserved"]}


@app.post("/pilot/reviews/{review_id}/cancel", dependencies=[Depends(require_operator)])
def cancel_fixture(review_id: int):
    accepted = dispatch.cancel(pilot_sessions(), review_id, repository=PILOT_REPOSITORY)
    logger.info("pilot cancellation review_id=%s accepted=%s", review_id, accepted)
    return {"cancelled": accepted}

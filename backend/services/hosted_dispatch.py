"""PostgreSQL state machine for the closed, synthetic hosted review pilot."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
import uuid

from sqlalchemy import func, or_, select, true, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from backend.db.models import Installation, Review, ReviewOutbox

MAX_PUBLISH = 4
MAX_GENERATIONS = 3
MAX_ATTEMPTS = 2
PUBLISH_LEASE = timedelta(seconds=30)
EXECUTION_LEASE = timedelta(seconds=120)
DELIVERY_GRACE = timedelta(minutes=10)
SINGLE_ATTEMPT_EXHAUSTED = "Initial pilot reservation spent; operator review required."
_TERMINAL_PUBLISH = {"terminal", "exhausted", "rate_limited_exhausted"}
RATE_LIMITED_PUBLICATION = ("rate_limited", "rate_limited_exhausted")


class PublishRejected(Exception):
    """The publisher definitively rejected this event."""


class PublishRateLimited(Exception):
    """The provider rejected publication with HTTP 429."""


@dataclass(frozen=True)
class ExecutionClaim:
    event_id: uuid.UUID
    review_id: int
    fence: int
    pr_number: int
    installation_id: int
    repo_id: int
    head_sha: str
    base_sha: str


def _clock(db: Session):
    return db.scalar(select(func.clock_timestamp()))


def _repository_scope(repository: tuple[int, int] | None):
    return true() if repository is None else tuple_(Review.installation_id, Review.repo_id) == repository


def dispatch(sessions: sessionmaker, publish: Callable[[uuid.UUID], str | None], *,
             limit: int = 4, repository: tuple[int, int] | None = None) -> int:
    """Publish a bounded batch using the event UUID as the provider idempotency key."""
    sent = 0
    for _ in range(min(max(limit, 0), 8)):
        with sessions.begin() as db:
            now = _clock(db)
            event = db.scalar(
                select(ReviewOutbox).join(Review).where(
                    Review.executor == "hosted", Review.status == "pending",
                    _repository_scope(repository),
                    Review.dispatch_generation == ReviewOutbox.generation,
                    ReviewOutbox.published_at.is_(None), ReviewOutbox.available_at <= now,
                    ReviewOutbox.publish_attempts < MAX_PUBLISH,
                    or_(ReviewOutbox.publish_failure.is_(None), ReviewOutbox.publish_failure.in_(("retryable", "rate_limited"))),
                    or_(ReviewOutbox.publish_lease_until.is_(None), ReviewOutbox.publish_lease_until <= now),
                ).order_by(ReviewOutbox.available_at, ReviewOutbox.id)
                .limit(1).with_for_update(of=ReviewOutbox, skip_locked=True)
            )
            if event is None:
                break
            event_id, token = event.id, uuid.uuid4()
            event.publish_claim = token
            event.publish_lease_until = now + PUBLISH_LEASE
            event.publish_attempts += 1
            attempt = event.publish_attempts

        failure, message_id = None, None
        try:
            message_id = publish(event_id)
            if message_id is not None and (not isinstance(message_id, str) or not 0 < len(message_id) <= 255):
                raise RuntimeError("Invalid publication receipt.")
        except PublishRejected:
            failure = "terminal"
        except PublishRateLimited:
            failure = "rate_limited_exhausted" if attempt == MAX_PUBLISH else "rate_limited"
        except Exception:
            # Timeout, quota, or an uncertain receipt can follow successful publication.
            failure = "exhausted" if attempt == MAX_PUBLISH else "retryable"

        with sessions.begin() as db:
            now = _clock(db)
            changed = db.execute(update(ReviewOutbox).where(
                ReviewOutbox.id == event_id, ReviewOutbox.publish_claim == token,
            ).values(
                publish_claim=None, publish_lease_until=None, publish_failure=failure,
                available_at=now + timedelta(seconds=5 * 2 ** (attempt - 1)),
                published_at=now if failure is None else None,
                message_id=message_id if failure is None else None,
            )).rowcount
            sent += int(bool(changed) and failure is None)
        if failure in RATE_LIMITED_PUBLICATION:
            break
    return sent


def _superseded(db: Session, review: Review) -> bool:
    return db.scalar(select(Review.id).where(
        Review.id > review.id, Review.executor == "hosted",
        Review.installation_id == review.installation_id, Review.repo_id == review.repo_id,
        Review.pr_number == review.pr_number,
        or_(Review.commit_sha != review.commit_sha, Review.base_sha != review.base_sha),
    ).limit(1)) is not None


def _terminal(review: Review, now, status: str, summary: str) -> None:
    review.status = status
    review.summary = summary
    review.completed_at = now
    review.execution_lease_until = None


def claim(
    sessions: sessionmaker, event_id: uuid.UUID, *, repository: tuple[int, int] | None = None,
    single_attempt_fixtures: tuple[int, ...] = (),
) -> ExecutionClaim | None:
    """Consume an event only once per generation. Recovery issues a new event."""
    try:
        with sessions.begin() as db:
            owner_query = (
                select(Installation.id).join(Review).join(ReviewOutbox)
                .where(ReviewOutbox.id == event_id, Review.executor == "hosted", _repository_scope(repository))
            )
            if db.scalar(owner_query.with_for_update(of=Installation)) is None:
                return None
            review = db.scalar(select(Review).join(ReviewOutbox).where(
                ReviewOutbox.id == event_id, Review.executor == "hosted",
                Review.dispatch_generation == ReviewOutbox.generation,
                _repository_scope(repository),
            ).with_for_update(of=Review))
            if review is None or review.status != "pending" or review.attempt >= MAX_ATTEMPTS:
                return None
            now = _clock(db)
            if single_attempt_fixtures:
                # Installation lock serializes fixture admissions and claims.
                # Count prior rows too, so preexisting duplicates fail closed.
                fixture_rows = db.scalar(select(func.count()).select_from(Review).where(
                    Review.executor == "hosted",
                    Review.installation_id == review.installation_id, Review.repo_id == review.repo_id,
                    Review.pr_number == review.pr_number,
                ))
                if review.pr_number not in single_attempt_fixtures or fixture_rows != 1 or review.attempt:
                    _terminal(review, now, "failed", SINGLE_ATTEMPT_EXHAUSTED)
                    return None
            if _superseded(db, review):
                _terminal(review, now, "skipped", "Superseded by a newer revision.")
                return None
            review.status = "running"
            review.started_at = now
            review.execution_lease_until = now + EXECUTION_LEASE
            review.attempt += 1
            return ExecutionClaim(
                event_id, review.id, review.attempt, review.pr_number, review.installation_id,
                review.repo_id, review.commit_sha, review.base_sha,
            )
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != "uq_one_running_review_per_pr":
            raise
        # The current PostgreSQL constraint also covers local attempts for this PR.
        # Acknowledging this delivery leaves the pending generation for reconciliation.
        return None


def _owned(db: Session, job: ExecutionClaim):
    review = db.scalar(select(Review).where(
        Review.id == job.review_id, Review.executor == "hosted", Review.status == "running",
        Review.attempt == job.fence,
    ).with_for_update())
    now = _clock(db)
    return (review if review and review.execution_lease_until > now else None), now


def remember_sandbox(sessions: sessionmaker, job: ExecutionClaim, name: str) -> bool:
    with sessions.begin() as db:
        review, now = _owned(db, job)
        if review is None:
            return False
        event = db.get(ReviewOutbox, job.event_id)
        event.sandbox_name = name
        event.sandbox_cleanup_after = now + EXECUTION_LEASE
        return True


def abandoned_sandboxes(sessions: sessionmaker, *,
                        repository: tuple[int, int] | None = None) -> list[tuple[uuid.UUID, str]]:
    with sessions.begin() as db:
        now = _clock(db)
        rows = db.execute(
            select(ReviewOutbox.id, ReviewOutbox.sandbox_name).join(Review).where(
                Review.executor == "hosted", ReviewOutbox.sandbox_name.is_not(None),
                _repository_scope(repository),
                ReviewOutbox.sandbox_cleanup_after <= now,
            ).order_by(ReviewOutbox.sandbox_cleanup_after)
            .limit(2).with_for_update(of=ReviewOutbox, skip_locked=True)
        ).all()
        for event_id, _ in rows:
            db.execute(update(ReviewOutbox).where(ReviewOutbox.id == event_id).values(
                sandbox_cleanup_after=now + timedelta(minutes=10),
            ))
        return [(event_id, name) for event_id, name in rows]


def mark_sandbox_destroyed(sessions: sessionmaker, event_id: uuid.UUID, name: str) -> None:
    with sessions.begin() as db:
        db.execute(update(ReviewOutbox).where(
            ReviewOutbox.id == event_id, ReviewOutbox.sandbox_name == name,
        ).values(sandbox_name=None, sandbox_cleanup_after=None))


def finish(sessions: sessionmaker, job: ExecutionClaim, *, evidence: str | None) -> bool:
    with sessions.begin() as db:
        db.scalar(select(Installation.id).where(Installation.id == job.installation_id).with_for_update())
        review, now = _owned(db, job)
        if review is None:
            return False
        if _superseded(db, review):
            _terminal(review, now, "skipped", "Superseded by a newer revision.")
        elif evidence is None:
            _terminal(review, now, "failed", "The scanner result failed validation.")
        else:
            review.hosted_evidence = evidence
            _terminal(review, now, "completed", "Synthetic Bandit evidence saved.")
        return True


def cancel(sessions: sessionmaker, review_id: int, *, repository: tuple[int, int] | None = None) -> bool:
    with sessions.begin() as db:
        statement = select(Review).where(
            Review.id == review_id, Review.executor == "hosted", Review.status.in_(("pending", "running")),
            _repository_scope(repository),
        )
        review = db.scalar(statement.with_for_update())
        if review is None:
            return False
        _terminal(review, _clock(db), "skipped", "Cancelled by the pilot operator.")
        return True


def reconcile(sessions: sessionmaker, *, limit: int = 8, repository: tuple[int, int] | None = None,
              single_attempt: bool = False) -> int:
    """Redrive expired attempts and lost deliveries, or record terminal exhaustion."""
    with sessions.begin() as db:
        now = _clock(db)
        rows = db.execute(select(Review, ReviewOutbox).join(ReviewOutbox).where(
            Review.executor == "hosted", Review.dispatch_generation == ReviewOutbox.generation,
            _repository_scope(repository),
            or_(
                (Review.status == "running") & (Review.execution_lease_until <= now),
                (Review.status == "pending") & or_(
                    ReviewOutbox.publish_failure.in_(_TERMINAL_PUBLISH),
                    (ReviewOutbox.publish_attempts >= MAX_PUBLISH) & (ReviewOutbox.publish_lease_until <= now),
                    ReviewOutbox.published_at <= now - DELIVERY_GRACE,
                ),
            ),
        ).order_by(Review.id).limit(min(max(limit, 0), 16))
            .with_for_update(of=Review, skip_locked=True)).all()
        for review, event in rows:
            if single_attempt and review.attempt > 0:
                _terminal(review, now, "failed", SINGLE_ATTEMPT_EXHAUSTED)
            elif _superseded(db, review):
                _terminal(review, now, "skipped", "Superseded by a newer revision.")
            elif (
                event.publish_failure == "terminal" or review.attempt >= MAX_ATTEMPTS
                or event.generation >= MAX_GENERATIONS
            ):
                _terminal(review, now, "failed", "Hosted dispatch or execution budget exhausted.")
            else:
                review.dispatch_generation += 1
                review.status = "pending"
                review.execution_lease_until = None
                db.add(ReviewOutbox(review_id=review.id, generation=review.dispatch_generation))
        return len(rows)

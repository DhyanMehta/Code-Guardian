"""Atomic hosted review admission for a future queue dispatcher."""

from __future__ import annotations

import re
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.db.models import Installation, Review, ReviewOutbox

_SHA = re.compile(r"[0-9a-f]{40}")
_REPO_NAME = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")


def enqueue_hosted_review(
    db: Session,
    *,
    installation_id: int,
    repo_id: int,
    repo_full_name: str,
    pr_number: int,
    head_sha: str,
    base_sha: str,
    request_key: str,
    standards_version: str | None = None,
) -> tuple[int, uuid.UUID]:
    """Flush review and event in the caller's transaction after authorization.

    A retry with the same scoped key returns the existing event. Reusing that
    key for a different revision is an error. The caller commits before sending
    a response or attempting to publish.
    """
    if (
        min(installation_id, repo_id, pr_number) < 1
        or not _SHA.fullmatch(head_sha) or not _SHA.fullmatch(base_sha)
        or len(repo_full_name) > 255 or not _REPO_NAME.fullmatch(repo_full_name)
        or not request_key.strip() or len(request_key) > 128
    ):
        raise ValueError("Incomplete hosted review identity.")

    db.execute(select(Installation.id).where(
        Installation.id == installation_id,
    ).with_for_update()).scalar_one()
    statement = (
        insert(Review)
        .values(
            installation_id=installation_id, repo_id=repo_id, repo_full_name=repo_full_name,
            pr_number=pr_number, commit_sha=head_sha, base_sha=base_sha,
            request_key=request_key, standards_version=standards_version,
            executor="hosted", status="pending",
        )
        .on_conflict_do_nothing(constraint="uq_hosted_review_request")
        .returning(Review.id)
    )
    created_id = db.execute(statement).scalar_one_or_none()
    if created_id is not None:
        event = ReviewOutbox(review_id=created_id)
        db.add(event)
        db.flush()
        return created_id, event.id

    review = db.execute(select(Review).filter_by(
        installation_id=installation_id, repo_id=repo_id, request_key=request_key,
    )).scalar_one()
    if (review.pr_number, review.commit_sha, review.base_sha) != (pr_number, head_sha, base_sha):
        raise ValueError("A hosted request key already belongs to a different PR revision.")
    event_id = db.execute(select(ReviewOutbox.id).filter_by(
        review_id=review.id, generation=review.dispatch_generation,
    )).scalar_one()
    return review.id, event_id

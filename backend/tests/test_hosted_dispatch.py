"""Integration cases sharing the disposable PostgreSQL pipeline fixture."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import func, select, update

from backend.db.models import Installation, Review, ReviewOutbox
from backend.services import hosted_dispatch as dispatch
from backend.services.review_outbox import enqueue_hosted_review
from backend.tests.test_postgres_pipeline import pg, pytestmark  # noqa: F401


def admit(sessions, *, key="delivery", head="a"):
    with sessions.begin() as db:
        if db.get(Installation, 37) is None:
            db.add(Installation(id=37, account_login="fixture"))
            db.flush()
        return enqueue_hosted_review(
            db, installation_id=37, repo_id=83, repo_full_name="fixture/repo",
            pr_number=1, head_sha=head * 40, base_sha="b" * 40, request_key=key,
        )


def expired(db, model, key, **values):
    db.execute(update(model).where(model.id == key).values(**{
        field: func.clock_timestamp() - interval for field, interval in values.items()
    }))


def test_ambiguous_send_reuses_event_key_and_consumer_only_commits_once(pg):
    _, sessions, _ = pg
    review_id, event_id = admit(sessions)
    publishes = []

    class SimulatedExit(BaseException):
        pass

    def lost_receipt(event):
        publishes.append(event)
        raise SimulatedExit

    with pytest.raises(SimulatedExit):
        dispatch.dispatch(sessions, lost_receipt)
    assert dispatch.dispatch(sessions, lambda _: pytest.fail("An active claim must not resend")) == 0
    with sessions.begin() as db:
        expired(db, ReviewOutbox, event_id, publish_lease_until=timedelta(seconds=1))

    def publish(event):
        publishes.append(event)
        return "fixture-receipt"

    assert dispatch.dispatch(sessions, publish) == 1
    assert publishes == [event_id, event_id]
    barrier = Barrier(2)

    def concurrent_claim(_):
        barrier.wait(timeout=5)
        return dispatch.claim(sessions, event_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [job for job in pool.map(concurrent_claim, range(2)) if job]
    assert len(jobs) == 1
    assert dispatch.finish(sessions, jobs[0], evidence='{"status":"clean"}')
    assert dispatch.claim(sessions, event_id) is None
    assert not dispatch.finish(sessions, jobs[0], evidence="late")
    with sessions() as db:
        review = db.get(Review, review_id)
        assert (review.attempt, review.status, review.hosted_evidence) == (1, "completed", '{"status":"clean"}')


def test_expired_claim_redrives_and_cancellation_fences_late_results(pg):
    _, sessions, _ = pg
    review_id, first = admit(sessions)
    old = dispatch.claim(sessions, first)
    assert dispatch.remember_sandbox(sessions, old, "fixture-guest")
    with sessions.begin() as db:
        expired(db, Review, review_id, execution_lease_until=timedelta(seconds=1))
    assert dispatch.reconcile(sessions) == 1
    assert dispatch.claim(sessions, first) is None
    with sessions() as db:
        second = db.scalar(select(ReviewOutbox.id).filter_by(review_id=review_id, generation=2))
        assert db.get(ReviewOutbox, first).sandbox_name == "fixture-guest"
    new = dispatch.claim(sessions, second)
    assert new.fence == 2
    assert not dispatch.finish(sessions, old, evidence="late attempt")
    assert dispatch.cancel(sessions, review_id)
    assert not dispatch.finish(sessions, new, evidence="cancelled attempt")
    assert dispatch.reconcile(sessions) == 0


def test_superseded_and_local_reviews_cannot_be_claimed(pg):
    _, sessions, _ = pg
    review_id, old = admit(sessions, key="old")
    _, latest = admit(sessions, key="new", head="c")
    with sessions.begin() as db:
        local = Review(repo_full_name="fixture/local", pr_number=1, status="pending")
        db.add(local)
        db.flush()
        event = ReviewOutbox(review_id=local.id)
        db.add(event)
        db.flush()
        local_event = event.id
    assert dispatch.claim(sessions, local_event) is None
    assert dispatch.claim(sessions, old) is None
    assert dispatch.claim(sessions, latest)
    with sessions() as db:
        assert db.get(Review, review_id).status == "skipped"


def test_lost_delivery_and_publish_failures_are_reconciled(pg):
    _, sessions, _ = pg
    review_id, first = admit(sessions)

    def temporary(_):
        raise TimeoutError("must not persist provider body")

    assert dispatch.dispatch(sessions, temporary) == 0
    with sessions.begin() as db:
        assert db.get(ReviewOutbox, first).publish_failure == "retryable"
        expired(db, ReviewOutbox, first, available_at=timedelta(seconds=1))
    assert dispatch.dispatch(sessions, lambda _: "receipt") == 1
    with sessions.begin() as db:
        expired(db, ReviewOutbox, first, published_at=timedelta(hours=1))
    assert dispatch.reconcile(sessions) == 1
    assert dispatch.claim(sessions, first) is None

    def rejected(_):
        raise dispatch.PublishRejected()

    assert dispatch.dispatch(sessions, rejected) == 0
    assert dispatch.reconcile(sessions) == 1
    with sessions() as db:
        assert db.get(Review, review_id).status == "failed"


def test_protected_fixture_pipeline_persists_validated_evidence(pg, monkeypatch):
    import asyncio
    import json
    from uuid import UUID, uuid4

    from fastapi.testclient import TestClient

    from backend import pilot_app
    from backend.services import hosted_pilot
    from backend.tools.sandbox_evidence import validate_bandit_output

    _, sessions, _ = pg
    monkeypatch.setattr(pilot_app, "pilot_sessions", lambda: sessions)
    monkeypatch.delenv("HOSTED_PILOT_ENABLED", raising=False)
    client = TestClient(pilot_app.app)
    assert client.post("/pilot/reconcile").status_code == 503
    monkeypatch.setenv("HOSTED_PILOT_ENABLED", "1")
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("VERCEL_ENV", "preview")
    monkeypatch.setenv("VERCEL_TARGET_ENV", "preview")
    token = "test-only-operator-credential-not-for-production"
    monkeypatch.setenv("HOSTED_PILOT_TOKEN", token)
    assert client.post("/pilot/reconcile").status_code == 401
    assert client.get("/pilot/status").status_code == 401
    assert client.get("/pilot/ready").status_code == 401
    headers = {"authorization": f"Bearer {token}", "idempotency-key": str(uuid4())}
    monkeypatch.setenv("HOSTED_PILOT_BANDIT_SNAPSHOT", "")
    assert client.get("/pilot/ready", headers=headers).status_code == 503
    assert client.post("/pilot/fixtures/finding", headers=headers).status_code == 503
    monkeypatch.setenv("HOSTED_PILOT_BANDIT_SNAPSHOT", "snap_fixture")
    assert client.get("/pilot/ready", headers=headers).json() == {
        "ready": True, "checks": {"snapshot_configuration": "ok", "database_schema": "ok"},
    }
    answer = client.post("/pilot/fixtures/finding", headers=headers)
    assert answer.status_code == 202, answer.text
    assert client.get("/pilot/status", headers=headers).json()["active"] == 1
    assert client.post("/pilot/fixtures/finding", headers=headers).json() == answer.json()
    assert client.post("/pilot/fixtures/clean", headers=headers).status_code == 409
    assert client.post("/pilot/fixtures/customer", headers=headers).status_code == 422

    sent = []
    event_id = UUID(answer.json()["event_id"])
    with sessions.begin() as db:
        db.get(ReviewOutbox, event_id).publish_failure = "rate_limited"
    assert client.get("/pilot/status", headers=headers).json()["queue_rate_limited"] == 1

    def publisher(event_id):
        sent.append(event_id)
        return None  # Accepted, with a deferred receipt.

    monkeypatch.setattr(hosted_pilot, "publish_event", publisher)
    assert client.post("/pilot/reconcile", headers=headers).json()["published"] == 1
    assert len(sent) == 1

    scans = []

    async def scanner(snapshot, **kwargs):
        scans.append(snapshot)
        output = b'{"results":[{"filename":"fixture.py","line_number":2,"test_id":"B101","issue_severity":"LOW"}],"errors":[]}'
        return validate_bandit_output(snapshot, 1, output)

    asyncio.run(hosted_pilot.consume(sessions, sent[0], snapshot_id="snap_fixture", scanner=scanner))
    asyncio.run(hosted_pilot.consume(sessions, sent[0], snapshot_id="snap_fixture", scanner=scanner))
    assert len(scans) == 1
    assert client.get("/pilot/status", headers=headers).json() == {
        "active": 0, "oldest_active_at": None, "queue_rate_limited": 0,
    }
    with sessions() as db:
        review = db.get(Review, answer.json()["review_id"])
        assert review.status == "completed" and review.attempt == 1
        assert review.delivery_status is None and review.autofix_status is None
        assert json.loads(review.hosted_evidence)["findings"][0]["rule_id"] == "B101"


@pytest.mark.parametrize("environment, target", [("production", "production"), ("preview", "production"), ("", "")])
def test_pilot_rejects_non_preview_deployments_before_opening_database(monkeypatch, environment, target):
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from backend import pilot_app

    token = "test-only-operator-credential-not-for-production"
    monkeypatch.setenv("HOSTED_PILOT_ENABLED", "1")
    monkeypatch.setenv("HOSTED_PILOT_TOKEN", token)
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("VERCEL_ENV", environment)
    monkeypatch.setenv("VERCEL_TARGET_ENV", target)
    monkeypatch.setattr(pilot_app, "pilot_sessions", lambda: pytest.fail("Disabled pilot accessed database"))
    headers = {"authorization": f"Bearer {token}", "idempotency-key": str(uuid4())}
    client = TestClient(pilot_app.app)
    for method, path in (("GET", "/pilot/ready"), ("POST", "/pilot/fixtures/clean"),
                         ("POST", "/pilot/reconcile"), ("POST", "/pilot/reviews/1/cancel")):
        assert client.request(method, path, headers=headers).status_code == 503


def test_queue_rate_limit_is_visible_and_bounded(pg):
    _, sessions, _ = pg
    _, event_id = admit(sessions)
    _, other_event = admit(sessions, key="other-new-event")
    with sessions.begin() as db:
        expired(db, ReviewOutbox, event_id, available_at=timedelta(minutes=1))
    calls = []

    def throttled(event):
        calls.append(event)
        raise dispatch.PublishRateLimited()

    for attempt in range(1, dispatch.MAX_PUBLISH + 1):
        assert dispatch.dispatch(sessions, throttled, limit=2) == 0
        with sessions.begin() as db:
            event = db.get(ReviewOutbox, event_id)
            assert event.publish_attempts == attempt
            if attempt < dispatch.MAX_PUBLISH:
                assert event.publish_failure == "rate_limited"
                expired(db, ReviewOutbox, event_id, available_at=timedelta(minutes=1))
            else:
                assert event.publish_failure == "rate_limited_exhausted"
            assert db.get(ReviewOutbox, other_event).publish_attempts == 0
    assert calls == [event_id] * dispatch.MAX_PUBLISH
    assert dispatch.reconcile(sessions) == 1


def test_overlapping_pilot_recoveries_share_the_publication_lease(pg, monkeypatch):
    import asyncio
    from threading import Event
    from backend.services import hosted_pilot

    _, sessions, _ = pg
    installation_id, repo_id = hosted_pilot.PILOT_REPOSITORY
    with sessions.begin() as db:
        db.add(Installation(id=installation_id, account_login="fixture"))
        db.flush()
        _, event_id = enqueue_hosted_review(
            db, installation_id=installation_id, repo_id=repo_id, repo_full_name="fixture/pilot",
            pr_number=1, head_sha="a" * 40, base_sha="b" * 40, request_key="stranded",
        )
    entered, release = Event(), Event()
    sent = []

    def publish(event):
        sent.append(event)
        entered.set()
        if not release.wait(timeout=5):
            raise TimeoutError("Fixture sender was not released.")
        return "fixture-receipt"

    monkeypatch.setattr(hosted_pilot, "publish_event", publish)

    async def overlap():
        initial = asyncio.create_task(hosted_pilot.recover_pilot(sessions))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            assert (await hosted_pilot.recover_pilot(sessions))["published"] == 0
        finally:
            release.set()
        assert (await initial)["published"] == 1
        assert (await hosted_pilot.recover_pilot(sessions))["published"] == 0

    asyncio.run(overlap())
    assert sent == [event_id]


def test_pilot_cannot_publish_recover_claim_cancel_or_clean_other_repositories(pg):
    from backend.services.hosted_pilot import INSTALLATION_ID, PILOT_REPOSITORY

    _, sessions, _ = pg
    with sessions.begin() as db:
        db.add(Installation(id=INSTALLATION_ID, account_login="synthetic"))
        db.flush()
        other_review, other_event = enqueue_hosted_review(
            db, installation_id=INSTALLATION_ID, repo_id=83, repo_full_name="fixture/other",
            pr_number=1, head_sha="a" * 40, base_sha="b" * 40, request_key="other",
        )
    assert dispatch.dispatch(sessions, lambda _: pytest.fail("out-of-scope publish"), repository=PILOT_REPOSITORY) == 0
    assert dispatch.claim(sessions, other_event, repository=PILOT_REPOSITORY) is None
    assert not dispatch.cancel(sessions, other_review, repository=PILOT_REPOSITORY)
    unrelated = dispatch.claim(sessions, other_event)
    assert dispatch.remember_sandbox(sessions, unrelated, "other-guest")
    with sessions.begin() as db:
        expired(db, Review, other_review, execution_lease_until=timedelta(seconds=1))
        expired(db, ReviewOutbox, other_event, sandbox_cleanup_after=timedelta(seconds=1))
    assert dispatch.reconcile(sessions, repository=PILOT_REPOSITORY) == 0
    assert dispatch.abandoned_sandboxes(sessions, repository=PILOT_REPOSITORY) == []
    with sessions() as db:
        assert db.get(Review, other_review).status == "running"
        assert db.get(ReviewOutbox, other_event).sandbox_name == "other-guest"


def test_abandoned_guest_cleanup_is_bounded_and_retriable(pg):
    _, sessions, _ = pg
    review_id, event_id = admit(sessions)
    job = dispatch.claim(sessions, event_id)
    assert dispatch.remember_sandbox(sessions, job, "fixture-guest")
    assert dispatch.cancel(sessions, review_id)
    assert dispatch.abandoned_sandboxes(sessions) == []
    with sessions.begin() as db:
        expired(db, ReviewOutbox, event_id, sandbox_cleanup_after=timedelta(seconds=1))
    assert dispatch.abandoned_sandboxes(sessions) == [(event_id, "fixture-guest")]
    assert dispatch.abandoned_sandboxes(sessions) == []
    dispatch.mark_sandbox_destroyed(sessions, event_id, "fixture-guest")
    with sessions() as db:
        assert db.get(ReviewOutbox, event_id).sandbox_name is None

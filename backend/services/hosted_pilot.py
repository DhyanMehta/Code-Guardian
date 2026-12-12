"""Trusted orchestration for two built-in, non-customer scan fixtures."""

import asyncio
from datetime import timedelta
import hashlib
import json
import os
import re
from functools import lru_cache
from uuid import UUID

from sqlalchemy.orm import sessionmaker

from backend.db.database import create_application_engine
from backend.services import hosted_dispatch as dispatch
from backend.tools import vercel_bandit
from backend.tools.results import ScannerExecutionError, ScannerOutputError
from backend.tools.sandbox_evidence import BanditSnapshot, SCHEMA_VERSION

TOPIC = "codeguardian-bandit-pilot"
RECOVERY_TOPIC = "codeguardian-pilot-recovery"
RECOVERY_SCHEDULE = "codeguardian-pilot-recovery"
RECOVERY_EXPRESSION = "*/15 * * * *"
INSTALLATION_ID = 2_147_000_000
REPO_ID = 2_147_000_001
PILOT_REPOSITORY = (INSTALLATION_ID, REPO_ID)
BASE_SHA = "0" * 40
PILOT_FIXTURE_NUMBERS = {"clean": 1, "finding": 2}
FIXTURES = {
    "clean": b"def fixture():\n    return 1\n",
    "finding": b"def fixture(value):\n    assert value\n",
}


def fixture_snapshot(fixture: str) -> BanditSnapshot:
    data = FIXTURES[fixture]
    # Synthetic revision labels only. No Git checkout or user-supplied source.
    return BanditSnapshot.create(REPO_ID, hashlib.sha256(data).hexdigest()[:40], {"fixture.py": data})


@lru_cache(maxsize=1)
def _sessions(database_url: str) -> sessionmaker:
    return sessionmaker(bind=create_application_engine(database_url))


class PilotConfigurationError(RuntimeError):
    """The protected preview was not configured for this deployment."""


def pilot_enabled() -> bool:
    return (
        os.environ.get("HOSTED_PILOT_ENABLED") == "1"
        and os.environ.get("VERCEL") == "1"
        and os.environ.get("VERCEL_ENV") == "preview"
        and os.environ.get("VERCEL_TARGET_ENV") == "preview"
    )


def pilot_sessions() -> sessionmaker:
    database_url = os.environ.get("HOSTED_PILOT_DATABASE_URL")
    if not pilot_enabled() or not database_url:
        raise PilotConfigurationError("Synthetic pilot database is unavailable.")
    return _sessions(database_url)


def configured_snapshot() -> str | None:
    value = os.environ.get("HOSTED_PILOT_BANDIT_SNAPSHOT", "")
    return value if re.fullmatch(r"snap_[A-Za-z0-9_-]{1,120}", value) else None


def publish_event(event_id: UUID) -> str | None:
    from vercel.queue import send

    async def send_event():
        try:
            async with asyncio.timeout(8):
                return await send(
                    TOPIC, {"version": 1, "event_id": str(event_id)},
                    idempotency_key=str(event_id), retention=timedelta(minutes=30),
                )
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if status == 429:
                raise dispatch.PublishRateLimited() from None
            if status in {400, 401, 403, 404, 413, 422}:
                raise dispatch.PublishRejected() from None
            raise RuntimeError("Queue publication was not confirmed.") from None

    return asyncio.run(send_event())


async def consume(sessions: sessionmaker, event_id: UUID, *, snapshot_id: str, scanner=vercel_bandit.scan):
    job = await asyncio.to_thread(
        dispatch.claim, sessions, event_id, repository=PILOT_REPOSITORY,
        single_attempt_fixtures=tuple(PILOT_FIXTURE_NUMBERS.values()),
    )
    if job is None:
        return
    fixture = next((key for key, number in PILOT_FIXTURE_NUMBERS.items() if number == job.pr_number), None)
    snapshot = fixture_snapshot(fixture) if fixture is not None else None
    if (
        snapshot is None or snapshot.head_sha != job.head_sha or job.installation_id != INSTALLATION_ID
        or job.repo_id != REPO_ID or job.base_sha != BASE_SHA
    ):
        await asyncio.to_thread(dispatch.finish, sessions, job, evidence=None)
        return
    name = vercel_bandit.guest_name(event_id)
    if not await asyncio.to_thread(dispatch.remember_sandbox, sessions, job, name):
        return
    status = "complete"
    try:
        findings = await scanner(snapshot, event_id=event_id, snapshot_id=snapshot_id)
    except ScannerOutputError as exc:
        if not exc.partial_findings:
            await asyncio.to_thread(dispatch.finish, sessions, job, evidence=None)
            return
        status, findings = "partial", exc.partial_findings
    except ScannerExecutionError:
        await asyncio.to_thread(dispatch.finish, sessions, job, evidence=None)
        return
    except Exception:
        # Preserve the lease and guest identity for reconciliation and cleanup.
        raise RuntimeError("Synthetic scanner execution was interrupted.") from None
    else:
        await asyncio.to_thread(dispatch.mark_sandbox_destroyed, sessions, event_id, name)
    evidence = json.dumps({
        "version": SCHEMA_VERSION, "status": status, "manifest_sha256": snapshot.digest,
        "scanner": "bandit", "scanner_version": "1.8.2", "snapshot_id": snapshot_id,
        "head_sha": job.head_sha, "base_sha": job.base_sha,
        "findings": [item.to_prompt_dict() for item in findings],
    })
    await asyncio.to_thread(dispatch.finish, sessions, job, evidence=evidence)


async def cleanup(sessions: sessionmaker) -> int:
    cleaned = 0
    for event_id, name in await asyncio.to_thread(dispatch.abandoned_sandboxes, sessions, repository=PILOT_REPOSITORY):
        try:
            await vercel_bandit.destroy_guest(event_id, name)
        except Exception:
            # Keep the durable identity for another operator reconciliation.
            continue
        await asyncio.to_thread(dispatch.mark_sandbox_destroyed, sessions, event_id, name)
        cleaned += 1
    return cleaned


async def recover_pilot(sessions: sessionmaker) -> dict[str, int]:
    recovered = await asyncio.to_thread(
        dispatch.reconcile, sessions, repository=PILOT_REPOSITORY, single_attempt=True,
    )
    published = await asyncio.to_thread(dispatch.dispatch, sessions, publish_event, limit=2, repository=PILOT_REPOSITORY)
    return {"recovered": recovered, "published": published, "cleaned": await cleanup(sessions)}

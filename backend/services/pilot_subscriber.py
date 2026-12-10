"""Registered only in the operator's protected Vercel pilot build."""

import logging
import os
from uuid import UUID

from vercel.queue import subscribe

from backend.services.hosted_pilot import (
    RECOVERY_EXPRESSION, RECOVERY_SCHEDULE, RECOVERY_TOPIC, TOPIC,
    configured_snapshot, consume, pilot_sessions, recover_pilot,
)

logger = logging.getLogger(__name__)


@subscribe(topic=TOPIC, consumer_group="bandit-pilot", max_concurrency=1, max_attempts=3, retry_after=30)
async def receive_fixture(payload) -> None:
    if (
        not isinstance(payload, dict) or set(payload) != {"version", "event_id"}
        or type(payload["version"]) is not int or payload["version"] != 1
        or not isinstance(payload["event_id"], str) or len(payload["event_id"]) != 36
    ):
        return
    try:
        event_id = UUID(payload["event_id"])
    except ValueError:
        return
    snapshot_id = configured_snapshot()
    if snapshot_id is None:
        raise RuntimeError("Trusted Bandit snapshot is unavailable.")
    try:
        await consume(pilot_sessions(), event_id, snapshot_id=snapshot_id)
    except Exception:
        raise RuntimeError("Synthetic pilot delivery could not be processed.") from None


@subscribe(topic=RECOVERY_TOPIC, consumer_group="pilot-recovery", max_concurrency=1, max_attempts=3, retry_after=30)
async def recover_fixtures(payload) -> None:
    if os.environ.get("HOSTED_PILOT_SCHEDULED_RECOVERY") != "1":
        return
    if (
        not isinstance(payload, dict) or payload.get("name") != RECOVERY_SCHEDULE
        or payload.get("namespace") != "default" or payload.get("source") != "static"
        or payload.get("expression") != RECOVERY_EXPRESSION or "payload" in payload
        or not all(isinstance(payload.get(key), str) and payload[key]
                   for key in ("scheduleId", "executionId", "scheduledAt"))
    ):
        return
    if configured_snapshot() is None:
        raise RuntimeError("Trusted Bandit snapshot is unavailable.")
    try:
        counts = await recover_pilot(pilot_sessions())
    except Exception:
        raise RuntimeError("Synthetic pilot recovery could not be completed.") from None
    logger.info("scheduled pilot reconciliation recovered=%(recovered)s published=%(published)s cleaned=%(cleaned)s", counts)

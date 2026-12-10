"""Private Queue consumer registered only by the optional schedule overlay."""

import logging
import os

from vercel.queue import subscribe

from backend.services.hosted_pilot import (
    RECOVERY_EXPRESSION, RECOVERY_SCHEDULE, RECOVERY_TOPIC,
    configured_snapshot, pilot_enabled, pilot_sessions, recover_pilot,
)

logger = logging.getLogger(__name__)


@subscribe(topic=RECOVERY_TOPIC, consumer_group="pilot-recovery", max_concurrency=1, max_attempts=3, retry_after=30)
async def recover_fixtures(payload) -> None:
    if not pilot_enabled() or os.environ.get("HOSTED_PILOT_SCHEDULED_RECOVERY") != "1":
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

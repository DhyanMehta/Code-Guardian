"""Registered only in the operator's protected Vercel pilot build."""

from uuid import UUID

from vercel.queue import subscribe

from backend.services.hosted_pilot import TOPIC, configured_snapshot, consume, pilot_enabled, pilot_sessions


@subscribe(topic=TOPIC, consumer_group="bandit-pilot", max_concurrency=1, max_attempts=3, retry_after=30)
async def receive_fixture(payload) -> None:
    if not pilot_enabled():
        return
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

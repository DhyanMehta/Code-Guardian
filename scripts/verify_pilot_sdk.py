"""Run with the pilot lock installed. Uses only the local embedded Queue."""

import asyncio
import json
from pathlib import Path
import tomllib
from unittest.mock import patch
from uuid import uuid4

from vercel.queue.embedded import embedded_queue_service
from vercel.sandbox import NetworkPolicy, SandboxResources, SnapshotSource

from backend import pilot_app  # exercise imports against the pilot dependencies
from backend.services import pilot_recovery_subscriber, pilot_subscriber


async def verify():
    assert pilot_app.app
    assert NetworkPolicy.deny_all()
    SandboxResources(vcpus=2, memory=4096)
    SnapshotSource(snapshot_id="snap_fixture")
    fixture = uuid4()
    seen = []
    delivered = asyncio.Event()
    recovered = asyncio.Event()
    recovery_calls = []
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / "deploy/pilot/vercel.recovery.json").read_text(encoding="utf-8"))
    rule = config.pop("schedules")[pilot_recovery_subscriber.RECOVERY_SCHEDULE]
    assert config == json.loads((root / "vercel.json").read_text(encoding="utf-8"))
    assert rule == {"schedule": pilot_recovery_subscriber.RECOVERY_EXPRESSION, "topic": pilot_recovery_subscriber.RECOVERY_TOPIC}
    def entrypoints(profile):
        with (root / "deploy" / "pilot" / profile).open("rb") as file:
            return [item["entrypoint"] for item in tomllib.load(file)["tool"]["vercel"]["subscribers"]]

    assert entrypoints("pyproject.toml") == [pilot_subscriber.__name__]
    assert entrypoints("pyproject.recovery.toml") == [pilot_subscriber.__name__, pilot_recovery_subscriber.__name__]

    async def record(sessions, event_id, *, snapshot_id):
        assert sessions == "test-session-factory"
        assert snapshot_id == "snap_fixture"
        seen.append(event_id)
        delivered.set()

    async def record_recovery(sessions):
        assert sessions == "test-session-factory"
        recovery_calls.append(sessions)
        recovered.set()
        return {"recovered": 1, "published": 1, "cleaned": 0}

    occurrence = {
        "scheduleId": "sch_fixture", "executionId": "schx_fixture", "name": pilot_recovery_subscriber.RECOVERY_SCHEDULE,
        "namespace": "default", "scheduledAt": "2026-12-10T09:00:00.000Z",
        "expression": pilot_recovery_subscriber.RECOVERY_EXPRESSION, "source": "static",
    }

    with (
        patch.dict("os.environ", {
            "HOSTED_PILOT_BANDIT_SNAPSHOT": "snap_fixture", "HOSTED_PILOT_SCHEDULED_RECOVERY": "0",
            "HOSTED_PILOT_ENABLED": "1", "VERCEL": "1", "VERCEL_ENV": "preview", "VERCEL_TARGET_ENV": "preview",
        }),
        patch.object(pilot_subscriber, "pilot_sessions", return_value="test-session-factory"),
        patch.object(pilot_subscriber, "consume", side_effect=record),
        patch.object(pilot_recovery_subscriber, "pilot_sessions", return_value="test-session-factory"),
        patch.object(pilot_recovery_subscriber, "recover_pilot", side_effect=record_recovery),
    ):
        await pilot_recovery_subscriber.recover_fixtures(occurrence)
        assert recovery_calls == []
        with patch.dict("os.environ", {"VERCEL_ENV": "production", "HOSTED_PILOT_SCHEDULED_RECOVERY": "1"}):
            await pilot_subscriber.receive_fixture({"version": 1, "event_id": str(fixture)})
            await pilot_recovery_subscriber.recover_fixtures(occurrence)
        assert seen == [] and recovery_calls == []
        async with embedded_queue_service() as service:
            client = service.get_async_client()
            await client.send(pilot_subscriber.TOPIC, {"version": 2, "event_id": str(uuid4())})
            await client.send(pilot_subscriber.TOPIC, {"version": 1, "event_id": str(fixture)})
            await asyncio.wait_for(delivered.wait(), timeout=5)
            with patch.dict("os.environ", {"HOSTED_PILOT_SCHEDULED_RECOVERY": "1"}):
                await client.send(pilot_recovery_subscriber.RECOVERY_TOPIC, {**occurrence, "name": "different-schedule"})
                await client.send(pilot_recovery_subscriber.RECOVERY_TOPIC, occurrence)
                await asyncio.wait_for(recovered.wait(), timeout=5)
    assert seen == [fixture]
    assert recovery_calls == ["test-session-factory"]


if __name__ == "__main__":
    asyncio.run(verify())
    print("Pinned Sandbox types and embedded Queue subscriber passed.")

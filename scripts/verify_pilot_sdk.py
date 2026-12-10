"""Run with the pilot lock installed. Uses only the local embedded Queue."""

import asyncio
from unittest.mock import patch
from uuid import uuid4

from vercel.queue.embedded import embedded_queue_service
from vercel.sandbox import NetworkPolicy, SandboxResources, SnapshotSource

from backend import pilot_app  # exercise imports against the pilot dependencies
from backend.services import pilot_subscriber


async def verify():
    assert pilot_app.app
    assert NetworkPolicy.deny_all()
    SandboxResources(vcpus=2, memory=4096)
    SnapshotSource(snapshot_id="snap_fixture")
    fixture = uuid4()
    seen = []
    delivered = asyncio.Event()

    async def record(sessions, event_id, *, snapshot_id):
        assert sessions == "test-session-factory"
        assert snapshot_id == "snap_fixture"
        seen.append(event_id)
        delivered.set()

    with (
        patch.dict("os.environ", {"HOSTED_PILOT_BANDIT_SNAPSHOT": "snap_fixture"}),
        patch.object(pilot_subscriber, "pilot_sessions", return_value="test-session-factory"),
        patch.object(pilot_subscriber, "consume", side_effect=record),
    ):
        async with embedded_queue_service() as service:
            client = service.get_async_client()
            await client.send(pilot_subscriber.TOPIC, {"version": 2, "event_id": str(uuid4())})
            await client.send(pilot_subscriber.TOPIC, {"version": 1, "event_id": str(fixture)})
            await asyncio.wait_for(delivered.wait(), timeout=5)
    assert seen == [fixture]


if __name__ == "__main__":
    asyncio.run(verify())
    print("Pinned Sandbox types and embedded Queue subscriber passed.")

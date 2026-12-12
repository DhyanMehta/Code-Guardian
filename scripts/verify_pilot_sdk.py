"""Run with the pilot lock installed. Uses only the local embedded Queue."""

import asyncio
from contextlib import aclosing
import json
from pathlib import Path
import tomllib
from unittest.mock import patch
from uuid import uuid4

from vercel.queue.embedded import embedded_queue_service
import httpx
from vercel.sandbox import (
    NetworkPolicy, SandboxClient, SandboxCredentials, SandboxResources, SandboxServiceOptions, SnapshotSource,
)

from backend import pilot_app  # exercise imports against the pilot dependencies
from backend.services import pilot_recovery_subscriber, pilot_subscriber
from backend.tools.vercel_bandit import (
    SandboxCreationAlreadySent, destroy_guest, guest_name, scan, single_creation_http_client,
)


async def verify_creation_transport():
    # Run real SDK retries with a fake HTTP transport and synthetic credentials.
    async def credentials():
        return SandboxCredentials("offline-only", "team_fixture", "prj_fixture")

    for case in ("success", "disconnect", "timeout", "lost_response", 429, 500, 503, "cancellation"):
        seen = []
        created = False
        reached_create = asyncio.Event()
        sandbox = {"sandbox": {"name": "fixture-guard", "currentSessionId": "sbx_fixture", "status": "running"}}

        async def reply(request):
            nonlocal created
            method, path = request.method, request.url.path
            seen.append((method, path))
            if (method, path) == ("POST", "/api/v3/sandboxes"):
                reached_create.set()
                if case == "disconnect":
                    raise httpx.ConnectError("offline disconnect", request=request)
                if case in ("success", "lost_response", "cancellation"):
                    created = True
                if case in ("timeout", "lost_response"):
                    raise httpx.ReadTimeout("offline timeout", request=request)
                if case == "cancellation":
                    await asyncio.Event().wait()
                if isinstance(case, int):
                    return httpx.Response(case, json={"error": {"message": "offline"}})
                return httpx.Response(200, json=sandbox)
            if path == "/api/v2/sandboxes/fixture-guard" and method in {"GET", "DELETE"}:
                if not created:
                    return httpx.Response(404, json={"error": {"message": "absent"}})
                if method == "DELETE":
                    created = False
                return httpx.Response(200, json=sandbox)
            raise AssertionError(f"Unexpected offline SDK request: {method} {path}")

        client = SandboxClient.create(
            options=SandboxServiceOptions(credentials_factory=credentials),
            httpx_client_factory=lambda: single_creation_http_client(httpx.MockTransport(reply)),
        )

        async def create():
            return await client.create_sandbox(name="fixture-guard", source=SnapshotSource(snapshot_id="snap_fixture"))

        async with aclosing(client):
            if case == "success":
                await create()
            elif case == "cancellation":
                task = asyncio.create_task(create())
                await asyncio.wait_for(reached_create.wait(), timeout=5)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                else:
                    raise AssertionError("Create did not propagate cancellation.")
            else:
                try:
                    await create()
                except SandboxCreationAlreadySent:
                    pass
                else:
                    raise AssertionError(f"SDK retry escaped the transport guard for {case}.")

            if created:
                handle = await client.get_sandbox(name="fixture-guard")
                await handle.destroy()
                assert not created
                assert ("GET", "/api/v2/sandboxes/fixture-guard") in seen
                assert ("DELETE", "/api/v2/sandboxes/fixture-guard") in seen

        count = seen.count(("POST", "/api/v3/sandboxes"))
        assert count == 1, (case, seen)
        print(f"Sandbox {case}: {count} forwarded create request")


async def verify_create_identity():
    from vercel import sandbox

    async def credentials():
        return SandboxCredentials("offline-only", "team_fixture", "prj_fixture")

    seen = []

    async def reply(request):
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={"sandbox": {
            "name": "different-fixture", "currentSessionId": "sbx_fixture", "status": "running",
        }})

    options = SandboxServiceOptions(credentials_factory=credentials)
    client = SandboxClient.create(
        options=options,
        httpx_client_factory=lambda: single_creation_http_client(httpx.MockTransport(reply)),
    )
    with (
        patch.object(SandboxClient, "create", return_value=client),
        patch.object(sandbox, "SandboxServiceOptions", return_value=options),
    ):
        try:
            await scan(pilot_app.fixture_snapshot("clean"), event_id=uuid4(), snapshot_id="snap_fixture")
        except ValueError as exc:
            assert str(exc) == "Sandbox identity could not be verified."
        else:
            raise AssertionError("Scanner accepted a mismatched created guest.")
    assert seen == [("POST", "/api/v3/sandboxes")]
    print("Sandbox create returned a mismatched identity: 0 DELETE requests")


async def verify_cleanup_identity():
    from vercel import sandbox
    from vercel.sandbox import SandboxApiError, SandboxResponseError

    async def credentials():
        return SandboxCredentials("offline-only", "team_fixture", "prj_fixture")

    event = uuid4()
    name = guest_name(event)
    for case in ("matched", "wrong", "wrong_project", "missing", "malformed", 404, 503, "timeout", "invalid_input"):
        seen = []
        present = True

        async def reply(request):
            nonlocal present
            assert request.url.path == f"/api/v2/sandboxes/{name}"
            seen.append(request.method)
            if request.method == "DELETE":
                present = False
            elif case == "timeout":
                await asyncio.Event().wait()
            elif case in (404, 503) or not present:
                return httpx.Response(case if isinstance(case, int) else 404, json={"error": {"message": "offline"}})
            payload = {"name": name, "currentSessionId": "sbx_fixture", "status": "running"}
            if case == "wrong":
                payload["name"] = "different-fixture"
            if case == "wrong_project":
                payload["projectId"] = "prj_other_fixture"
            if case == "missing":
                del payload["name"]
            if case == "malformed":
                payload["name"] = []
            return httpx.Response(200, json={"sandbox": payload})

        client = SandboxClient.create(
            options=SandboxServiceOptions(credentials_factory=credentials),
            httpx_client_factory=lambda: single_creation_http_client(httpx.MockTransport(reply)),
        )
        async with aclosing(client):
            with (
                patch.object(sandbox, "get_sandbox", client.get_sandbox),
                patch.object(sandbox, "SandboxServiceOptions", lambda: SandboxServiceOptions(credentials_factory=credentials)),
            ):
                expected = {
                    "wrong": ValueError, "wrong_project": ValueError,
                    "missing": SandboxResponseError, "malformed": SandboxResponseError,
                    503: SandboxApiError, "timeout": TimeoutError, "invalid_input": ValueError,
                }.get(case)
                try:
                    cleanup = destroy_guest(event, "invalid" if case == "invalid_input" else name)
                    if case == "timeout":
                        await asyncio.wait_for(cleanup, timeout=0.1)
                    else:
                        await cleanup
                except Exception as exc:
                    assert expected is not None and isinstance(exc, expected), (case, type(exc).__name__)
                    if case == 503:
                        assert exc.status_code == 503
                else:
                    assert expected is None, case
                if case == "matched":
                    await destroy_guest(event, name)
        assert seen.count("DELETE") == (1 if case == "matched" else 0)
        assert bool(seen) == (case != "invalid_input")
        print(f"Sandbox cleanup {case}: {seen.count('DELETE')} DELETE requests")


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
    asyncio.run(verify_creation_transport())
    asyncio.run(verify_cleanup_identity())
    asyncio.run(verify_create_identity())
    print("Pinned Sandbox types and embedded Queue subscriber passed.")

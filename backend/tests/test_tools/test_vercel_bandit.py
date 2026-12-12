import asyncio
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.services.hosted_pilot import fixture_snapshot
from backend.tools import vercel_bandit
from backend.tools.results import ScannerOutputError
from backend.tools.sandbox_evidence import MAX_OUTPUT_BYTES


async def fake_credentials():
    return SimpleNamespace(project_id="prj_fixture")


def fake_options():
    return SimpleNamespace(credentials_factory=fake_credentials)


class FakeSandbox:
    project_id = None
    def __init__(self, behavior):
        self.fs = self
        self.behavior = behavior
        self.writes = []
        self.commands = []
        self.destroyed = False

    async def mkdir(self, path, **kwargs):
        assert path.startswith("/tmp/codeguardian-fixture")

    async def write_bytes(self, path, data, **kwargs):
        self.writes.append((path, data, kwargs))

    async def run_command(self, command, args, **options):
        self.commands.append((command, args, options))
        if "-c" in args:
            return SimpleNamespace(returncode=int(self.behavior == "unsafe"))
        if self.behavior == "cancelled":
            raise asyncio.CancelledError()
        if self.behavior == "overflow":
            options["stderr"].write(b"x" * MAX_OUTPUT_BYTES)
        options["stdout"].write(b'{"results":[],"errors":[]}')
        return SimpleNamespace(returncode=0)


@pytest.mark.parametrize("behavior", ["clean", "unsafe", "overflow", "cancelled", "wrong_identity"])
def test_sandbox_boundary_and_cleanup(monkeypatch, behavior):
    box = FakeSandbox(behavior)
    creation = {}

    async def create(**kwargs):
        creation.update(kwargs)
        box.name = "different-fixture" if behavior == "wrong_identity" else kwargs["name"]
        return box

    async def destroy():
        box.destroyed = True

    box.destroy = destroy

    async def close():
        pass

    sdk = SimpleNamespace(
        SandboxClient=SimpleNamespace(create=lambda **_: SimpleNamespace(create_sandbox=create, aclose=close)),
        NetworkPolicy=SimpleNamespace(deny_all=lambda: "deny-all"),
        SandboxResources=SimpleNamespace, SnapshotSource=SimpleNamespace, SandboxServiceOptions=fake_options,
    )
    monkeypatch.setitem(sys.modules, "vercel", SimpleNamespace(sandbox=sdk))
    monkeypatch.setitem(sys.modules, "vercel.sandbox", sdk)
    monkeypatch.setenv("GROQ_API_KEY", "synthetic-controller-only")
    event_id = uuid4()
    operation = vercel_bandit.scan(fixture_snapshot("clean"), event_id=event_id, snapshot_id="snap_fixture")
    if behavior == "wrong_identity":
        with pytest.raises(ValueError, match="identity could not be verified"):
            asyncio.run(operation)
        assert not box.destroyed and not box.commands
        return
    if behavior == "clean":
        assert asyncio.run(operation) == []
    else:
        error = asyncio.CancelledError if behavior == "cancelled" else ScannerOutputError
        with pytest.raises(error):
            asyncio.run(operation)
    assert box.destroyed
    assert creation["name"] == vercel_bandit.guest_name(event_id)
    assert creation["network_policy"] == "deny-all" and creation["persistent"] is False
    assert creation["env"] == {} and creation["ports"] == [] and creation["mounts"] == {}
    assert creation["execution_time_limit"].total_seconds() == 60
    assert box.commands[0][2]["kill_after"] == 8
    if behavior == "unsafe":
        assert box.writes == []
    else:
        assert [path for path, _, _ in box.writes] == ["/tmp/codeguardian-fixture/fixture.py"]
        assert box.commands[1][2]["env"] == {} and box.commands[1][2]["kill_after"] == 20


@pytest.mark.parametrize("status", [404, 503])
def test_destroy_guest_only_ignores_confirmed_absence(monkeypatch, status):
    class LookupError(Exception):
        status_code = status

    async def lookup(*, name):
        calls.append(name)
        raise LookupError()

    calls = []
    sdk = SimpleNamespace(get_sandbox=lookup, SandboxServiceOptions=fake_options)
    monkeypatch.setitem(sys.modules, "vercel", SimpleNamespace(sandbox=sdk))
    event = uuid4()
    with pytest.raises(ValueError, match="durable event"):
        asyncio.run(vercel_bandit.destroy_guest(event, "wrong-name"))
    assert calls == []
    expected = vercel_bandit.guest_name(event)
    if status == 404:
        asyncio.run(vercel_bandit.destroy_guest(event, expected))
    else:
        with pytest.raises(LookupError):
            asyncio.run(vercel_bandit.destroy_guest(event, expected))
    assert calls == [expected]

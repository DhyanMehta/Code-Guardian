"""Vercel Sandbox adapter for the closed Bandit fixture pilot."""

import asyncio
import io
import logging
from contextlib import aclosing
from datetime import timedelta
from pathlib import PurePosixPath
from uuid import UUID

import httpx

from backend.tools.results import ScannerOutputError
from backend.tools.sandbox_evidence import BanditSnapshot, MAX_OUTPUT_BYTES, validate_bandit_output

logger = logging.getLogger(__name__)

_SCANNER_PYTHON = "/opt/codeguardian-bandit/venv/bin/python"
_WORKSPACE = "/tmp/codeguardian-fixture"
_PREFLIGHT = """
import importlib.metadata
import os
import socket
import sys

for name in os.environ:
    if name.startswith(("GITHUB_", "GROQ_", "PINECONE_", "NEON_", "VERCEL_OIDC_", "HOSTED_PILOT_")):
        sys.exit(1)
    if name in {"DATABASE_URL", "DATABASE_URL_UNPOOLED", "ALEMBIC_URL", "SESSION_SECRET",
                "TOKEN_ENCRYPTION_KEY", "VERCEL_TOKEN", "OIDC_TOKEN", "PGPASSWORD"}:
        sys.exit(1)
if importlib.metadata.version("bandit") != "1.8.2":
    sys.exit(1)
try:
    socket.getaddrinfo("example.com", 443)
except OSError:
    pass
else:
    sys.exit(1)
try:
    with socket.create_connection(("1.1.1.1", 443), timeout=2):
        sys.exit(1)
except OSError:
    pass
"""


class _Budget:
    remaining = MAX_OUTPUT_BYTES


class _Output(io.BytesIO):
    def __init__(self, budget, *, retain: bool):
        super().__init__()
        self.budget = budget
        self.retain = retain

    def write(self, data):
        self.budget.remaining -= len(data)
        if self.budget.remaining < 0:
            raise ScannerOutputError("bandit", "Isolated process output exceeded its limit.")
        return super().write(data) if self.retain else len(data)


class SandboxCreationAlreadySent(RuntimeError):
    """The reservation's creation request has already reached the transport."""


class SingleSandboxCreationTransport(httpx.AsyncBaseTransport):
    """Allow one create request in the SDK client owned by a reservation."""

    def __init__(self, upstream: httpx.AsyncBaseTransport):
        self.upstream = upstream
        self.creation_sent = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v3/sandboxes":
            if self.creation_sent:
                # A non-HTTP error stops the SDK's transient retry loop.
                raise SandboxCreationAlreadySent("Sandbox creation was already attempted.")
            self.creation_sent = True
        return await self.upstream.handle_async_request(request)

    async def aclose(self) -> None:
        await self.upstream.aclose()


def single_creation_http_client(transport=None) -> httpx.AsyncClient:
    upstream = transport if transport is not None else httpx.AsyncHTTPTransport(retries=0, trust_env=False)
    return httpx.AsyncClient(
        transport=SingleSandboxCreationTransport(upstream), follow_redirects=False, trust_env=False,
    )


def guest_name(event_id: UUID) -> str:
    return f"codeguardian-bandit-{event_id.hex}"


def _require_guest_identity(box, expected_name: str, project_id: str) -> None:
    # An explicit returned project ID can override the SDK's default scope.
    if getattr(box, "name", None) != expected_name or box.project_id not in (None, project_id):
        logger.warning("Sandbox identity could not be verified for %s.", expected_name)
        raise ValueError("Sandbox identity could not be verified.")


async def scan(snapshot: BanditSnapshot, *, event_id: UUID, snapshot_id: str):
    """Scan static fixture bytes with an operator-approved offline Bandit snapshot."""
    from vercel.sandbox import (
        NetworkPolicy, SandboxClient, SandboxResources, SandboxServiceOptions, SnapshotSource,
    )

    budget = _Budget()
    stdout, stderr = _Output(budget, retain=True), _Output(budget, retain=False)
    client = SandboxClient.create(httpx_client_factory=single_creation_http_client)
    async with aclosing(client), asyncio.timeout(90):
        name = guest_name(event_id)
        project_id = (await SandboxServiceOptions().credentials_factory()).project_id
        box = await client.create_sandbox(
            name=name, source=SnapshotSource(snapshot_id=snapshot_id),
            persistent=False, network_policy=NetworkPolicy.deny_all(), env={}, ports=[], mounts={},
            resources=SandboxResources(vcpus=2, memory=4096),
            execution_time_limit=timedelta(seconds=60),
        )
        _require_guest_identity(box, name, project_id)
        try:
            preflight = await box.run_command(
                _SCANNER_PYTHON, ["-I", "-c", _PREFLIGHT], sudo=False,
                env={"RES_OPTIONS": "attempts:1 timeout:1"}, kill_after=8, stdout=stderr, stderr=stderr,
            )
            if preflight.returncode != 0:
                raise ScannerOutputError("bandit", "Isolated fixture preflight failed.")
            await box.fs.mkdir(_WORKSPACE)
            for path, contents in snapshot.files:
                destination = f"{_WORKSPACE}/{path}"
                await box.fs.mkdir(str(PurePosixPath(destination).parent), recursive=True)
                await box.fs.write_bytes(destination, contents, mode=0o400)
            result = await box.run_command(
                _SCANNER_PYTHON, ["-I", "-m", "bandit", "-r", ".", "-f", "json", "-q", "--ignore-nosec"],
                cwd=_WORKSPACE, sudo=False, env={}, kill_after=20, stdout=stdout, stderr=stderr,
            )
        finally:
            _require_guest_identity(box, name, project_id)
            await box.destroy()
    return validate_bandit_output(snapshot, result.returncode, stdout.getvalue())


async def destroy_guest(event_id: UUID, name: str) -> None:
    from vercel import sandbox

    if name != guest_name(event_id):
        raise ValueError("Sandbox name does not match the durable event.")
    async with asyncio.timeout(8):
        try:
            project_id = (await sandbox.SandboxServiceOptions().credentials_factory()).project_id
            box = await sandbox.get_sandbox(name=name)
            _require_guest_identity(box, name, project_id)
            await box.destroy()
        except Exception as exc:
            # A nonpersistent VM may already be gone by reconciliation time.
            if getattr(exc, "status_code", None) != 404:
                raise

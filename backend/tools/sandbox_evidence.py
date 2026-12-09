"""Trusted validation for the first isolated Bandit proof."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath

from backend.tools.results import RawFinding, ScannerExecutionError, ScannerOutputError, Severity

MAX_FILES = 32
MAX_FILE_BYTES = 64 * 1024
MAX_SOURCE_BYTES = 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
MAX_FINDINGS = 100
SCHEMA_VERSION = 1
_PATH_COMPONENT = re.compile(r"[A-Za-z0-9_.-]+")
_GIT_SHA = re.compile(r"[0-9a-f]{40}")
_BANDIT_RULE = re.compile(r"B[0-9]{3}")
_SEVERITIES = {"LOW": Severity.LOW, "MEDIUM": Severity.MEDIUM, "HIGH": Severity.HIGH}


@dataclass(frozen=True)
class BanditSnapshot:
    """A manifest derived from bounded regular-file bytes in the trusted controller."""

    repository_id: int
    head_sha: str
    files: tuple[tuple[str, bytes], ...]

    @classmethod
    def create(cls, repository_id: int, head_sha: str, files: Mapping[str, bytes]) -> BanditSnapshot:
        if type(repository_id) is not int or repository_id <= 0 or not _GIT_SHA.fullmatch(head_sha):
            raise ValueError("Invalid repository revision.")
        if not 0 < len(files) <= MAX_FILES:
            raise ValueError("Unsupported file count.")
        names = set()
        total = 0
        for path, content in files.items():
            parts = PurePosixPath(path).parts
            if (
                not parts or len(path) > 240 or "/".join(parts) != path
                or not path.endswith(".py")
                or any(
                    part.lower() in {".", "..", ".git"} or not _PATH_COMPONENT.fullmatch(part)
                    for part in parts
                )
                or path.lower() in names
            ):
                raise ValueError("Invalid or duplicate snapshot path.")
            names.add(path.lower())
            if not isinstance(content, bytes) or len(content) > MAX_FILE_BYTES or b"\0" in content:
                raise ValueError("Invalid snapshot file content.")
            total += len(content)
            if total > MAX_SOURCE_BYTES:
                raise ValueError("Snapshot exceeds the source byte limit.")
        return cls(repository_id, head_sha, tuple(sorted(files.items())))

    @property
    def digest(self) -> str:
        entries = [(path, hashlib.sha256(content).hexdigest()) for path, content in self.files]
        manifest = json.dumps([SCHEMA_VERSION, self.repository_id, self.head_sha, entries])
        return hashlib.sha256(manifest.encode()).hexdigest()


def validate_bandit_output(snapshot: BanditSnapshot, exit_code: int, output: bytes) -> list[RawFinding]:
    """Bind bounded Bandit JSON to the controller-owned snapshot without copying snippets."""
    if exit_code not in (0, 1):
        raise ScannerExecutionError("bandit", "Isolated Bandit process failed.")
    if not output or len(output) > MAX_OUTPUT_BYTES:
        raise ScannerOutputError("bandit", "Invalid isolated output size.")
    try:
        payload = json.loads(output)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ScannerOutputError("bandit", "Invalid isolated Bandit JSON.") from None
    if not isinstance(payload, dict):
        raise ScannerOutputError("bandit", "Invalid isolated Bandit document.")
    rows, errors = payload.get("results"), payload.get("errors")
    if not isinstance(rows, list) or len(rows) > MAX_FINDINGS or not isinstance(errors, list):
        raise ScannerOutputError("bandit", "Invalid isolated Bandit records.")
    line_counts = {path: len(content.splitlines()) for path, content in snapshot.files}
    findings = []
    for row in rows:
        if not isinstance(row, dict):
            raise ScannerOutputError("bandit", "Invalid isolated Bandit record.")
        path, line = row.get("filename"), row.get("line_number")
        rule, severity = row.get("test_id"), row.get("issue_severity")
        if not isinstance(path, str) or not isinstance(rule, str) or not isinstance(severity, str):
            raise ScannerOutputError("bandit", "Invalid isolated Bandit fields.")
        path = path.replace("\\", "/").removeprefix("./")
        if (
            type(line) is not int or not 1 <= line <= line_counts.get(path, 0)
            or not _BANDIT_RULE.fullmatch(rule) or severity not in _SEVERITIES
        ):
            raise ScannerOutputError("bandit", "Finding is outside the isolated scan contract.")
        findings.append(RawFinding("bandit", rule, f"Bandit rule {rule}", _SEVERITIES[severity], path, line))
    if errors:
        raise ScannerOutputError("bandit", "Isolated Bandit coverage is incomplete.", partial_findings=findings)
    if bool(findings) != (exit_code == 1):
        raise ScannerOutputError("bandit", "Isolated scan exit status and findings disagree.")
    return findings

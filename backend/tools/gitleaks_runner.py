"""Pinned Gitleaks directory scan with a redacted, bounded result contract."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path

from backend.tools.results import (
    RawFinding, ScannerExecutionError, ScannerOutputError,
    ScannerTimeoutError, Severity, _resolve_executable, run_process,
)

SCANNER = "gitleaks"
GITLEAKS_VERSION = "8.30.1"
DEFAULT_TIMEOUT = 300
MAX_REPORT_BYTES = 4 * 1024 * 1024
_RULE = re.compile(r"[A-Za-z0-9_.-]{1,160}")


def parse_output(report_json: str, *, from_stdin: bool = False) -> list[RawFinding]:
    """Keep safe structured fields. Discard scanner descriptions and matches."""
    try:
        rows = json.loads(report_json)
    except (ValueError, RecursionError):
        raise ScannerOutputError(SCANNER, "Invalid JSON report.") from None
    if not isinstance(rows, list):
        raise ScannerOutputError(SCANNER, "Expected a JSON array of findings.")

    findings = []
    malformed = False
    for item in rows:
        if not isinstance(item, dict):
            malformed = True
            continue
        rule, path, line = item.get("RuleID"), item.get("File"), item.get("StartLine")
        if (
            not isinstance(rule, str) or not _RULE.fullmatch(rule)
            or not isinstance(path, str) or len(path) > 4096 or (not path and not from_stdin)
            or any(ord(char) < 32 for char in path)
            or type(line) is not int or line < 1
        ):
            malformed = True
            continue
        relative = "stdin" if from_stdin else path.replace("\\", "/")
        findings.append(RawFinding(SCANNER, rule, "Potential secret detected", Severity.HIGH, relative, line))
    if malformed:
        raise ScannerOutputError(SCANNER, "Malformed finding records.", partial_findings=findings)
    return findings


def _scan(command: list[str], *, timeout: int, input_data: bytes | None = None) -> int:
    # Keep provider stdout/stderr out of process memory and logs.
    try:
        return subprocess.run(
            command, timeout=timeout, check=False, input=input_data,
            stdin=subprocess.DEVNULL if input_data is None else None,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode
    except subprocess.TimeoutExpired:
        raise ScannerTimeoutError(SCANNER, "Directory scan exceeded its deadline.") from None
    except OSError:
        raise ScannerExecutionError(SCANNER, "Could not start directory scan.") from None


def run(target_path: str, *, timeout: int = DEFAULT_TIMEOUT, executable: str = "gitleaks") -> list[RawFinding]:
    """Scan a directory using the pinned native release."""
    return _run("dir", str(Path(target_path).resolve()), timeout, executable)


def screen_prompt(prompt: bytes) -> list[RawFinding]:
    """Classify bounded prompt bytes locally without writing input to disk."""
    if not prompt or len(prompt) > 64 * 1024:
        raise ScannerOutputError(SCANNER, "Invalid prompt size for local screening.")
    return _run("stdin", None, 10, "gitleaks", input_data=prompt)


def _run(mode, source, timeout, executable, *, input_data=None):
    binary = _resolve_executable(executable)
    with tempfile.TemporaryDirectory(prefix="codeguardian-gitleaks-") as tmp:
        root = Path(tmp)
        (root / "rules.toml").write_text("[extend]\nuseDefault = true\n", encoding="utf-8")
        (root / "ignore").touch()
        version = run_process(SCANNER, [binary, "version"], timeout=min(10, timeout))
        if version.returncode != 0 or version.stdout.strip() != GITLEAKS_VERSION:
            raise ScannerExecutionError(SCANNER, f"Gitleaks {GITLEAKS_VERSION} is required.")

        report = root / "report.json"
        command = [
            binary, mode, "--config", str(root / "rules.toml"),
            "--gitleaks-ignore-path", str(root / "ignore"), "--ignore-gitleaks-allow",
            "--redact=100", "--no-banner", "--report-format", "json",
            "--report-path", str(report), "--exit-code", "1",
        ]
        if source is not None:
            command.extend(["--", source])
        status = _scan(command, timeout=timeout) if input_data is None else _scan(
            command, timeout=timeout, input_data=input_data,
        )
        try:
            with report.open("rb") as stream:
                data = stream.read(MAX_REPORT_BYTES + 1)
            if len(data) > MAX_REPORT_BYTES:
                raise ScannerOutputError(SCANNER, "Directory report exceeded the output limit.")
            findings = parse_output(data.decode("utf-8"), from_stdin=mode == "stdin")
        except (OSError, UnicodeError):
            if status not in (0, 1):
                raise ScannerExecutionError(SCANNER, f"Directory scan exited {status}.") from None
            raise ScannerOutputError(SCANNER, "Directory scan report could not be read.") from None
        if status not in (0, 1):
            raise ScannerOutputError(SCANNER, f"Directory scan exited {status}.", partial_findings=findings)
        if bool(findings) != (status == 1):
            raise ScannerOutputError(SCANNER, "Directory report disagrees with exit status.", partial_findings=findings)
        return findings

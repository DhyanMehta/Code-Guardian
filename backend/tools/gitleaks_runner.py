"""Pinned Gitleaks directory scan with a redacted, bounded result contract."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from backend.tools.results import (
    RawFinding, ScannerExecutionError, ScannerNotFoundError, ScannerOutputError,
    ScannerTimeoutError, Severity, _resolve_executable, run_process,
)

SCANNER = "gitleaks"
GITLEAKS_VERSION = "8.30.1"
DEFAULT_TIMEOUT = 300
MAX_REPORT_BYTES = 4 * 1024 * 1024
_RULE = re.compile(r"[A-Za-z0-9_.-]{1,160}")
_DOCKER_IMAGE = f"zricethezav/gitleaks:v{GITLEAKS_VERSION}"


def parse_output(report_json: str, *, path_prefix: str = "") -> list[RawFinding]:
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
            or not isinstance(path, str) or not 0 < len(path) <= 4096
            or any(ord(char) < 32 for char in path)
            or type(line) is not int or line < 1
        ):
            malformed = True
            continue
        relative = path.replace("\\", "/")
        if path_prefix:
            relative = relative.removeprefix(path_prefix + "/")
        findings.append(RawFinding(SCANNER, rule, "Potential secret detected", Severity.HIGH, relative, line))
    if malformed:
        raise ScannerOutputError(SCANNER, "Malformed finding records.", partial_findings=findings)
    return findings


def _scan(command: list[str], *, timeout: int) -> int:
    # Keep provider stdout/stderr out of process memory and logs.
    try:
        return subprocess.run(
            command, timeout=timeout, check=False, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode
    except subprocess.TimeoutExpired:
        raise ScannerTimeoutError(SCANNER, "Directory scan exceeded its deadline.") from None
    except OSError:
        raise ScannerExecutionError(SCANNER, "Could not start directory scan.") from None


def run(target_path: str, *, timeout: int = DEFAULT_TIMEOUT, executable: str = "gitleaks") -> list[RawFinding]:
    """Scan a directory using a pinned native release or pinned Docker image."""
    binary = _resolve_executable(executable)
    source = str(Path(target_path).resolve())
    with tempfile.TemporaryDirectory(prefix="codeguardian-gitleaks-") as tmp:
        root = Path(tmp)
        (root / "rules.toml").write_text("[extend]\nuseDefault = true\n", encoding="utf-8")
        (root / "ignore").touch()
        base = [binary]
        try:
            version = run_process(SCANNER, [*base, "version"], timeout=min(10, timeout))
        except ScannerNotFoundError:
            docker = shutil.which("docker")
            if not docker:
                raise
            base = [
                docker, "run", "--rm", "--network", "none", "--read-only",
                "-v", f"{source}:/src:ro", "-v", f"{root}:/out", _DOCKER_IMAGE,
            ]
            version = run_process(SCANNER, [*base, "version"], timeout=min(10, timeout))
            source = "/src"
        if version.returncode != 0 or version.stdout.strip() != GITLEAKS_VERSION:
            raise ScannerExecutionError(SCANNER, f"Gitleaks {GITLEAKS_VERSION} is required.")

        output_dir = "/out" if source == "/src" and len(base) > 1 else str(root)
        report = root / "report.json"
        status = _scan([
            *base, "dir", "--config", f"{output_dir}/rules.toml",
            "--gitleaks-ignore-path", f"{output_dir}/ignore", "--ignore-gitleaks-allow",
            "--redact=100", "--no-banner", "--report-format", "json",
            "--report-path", f"{output_dir}/report.json", "--exit-code", "1", "--", source,
        ], timeout=timeout)
        try:
            with report.open("rb") as stream:
                data = stream.read(MAX_REPORT_BYTES + 1)
            if len(data) > MAX_REPORT_BYTES:
                raise ScannerOutputError(SCANNER, "Directory report exceeded the output limit.")
            findings = parse_output(data.decode("utf-8"), path_prefix="/src" if output_dir == "/out" else "")
        except (OSError, UnicodeError):
            if status not in (0, 1):
                raise ScannerExecutionError(SCANNER, f"Directory scan exited {status}.") from None
            raise ScannerOutputError(SCANNER, "Directory scan report could not be read.") from None
        if status not in (0, 1):
            raise ScannerOutputError(SCANNER, f"Directory scan exited {status}.", partial_findings=findings)
        if bool(findings) != (status == 1):
            raise ScannerOutputError(SCANNER, "Directory report disagrees with exit status.", partial_findings=findings)
        return findings

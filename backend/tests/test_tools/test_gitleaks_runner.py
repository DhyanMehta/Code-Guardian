"""Tests for the Gitleaks runner."""

from __future__ import annotations

import json

import pytest

from backend.tools import gitleaks_runner
from backend.tools.results import (
    ProcessOutput,
    ScannerExecutionError,
    ScannerNotFoundError,
    ScannerOutputError,
    Severity,
)

_SAMPLE = [
    {
        "RuleID": "generic-api-key",
        "Description": "Generic API Key",
        "File": "config/settings.py",
        "StartLine": 8,
        "Secret": "AKIA....",
    }
]


def test_parse_findings() -> None:
    findings = gitleaks_runner.parse_output(json.dumps(_SAMPLE))
    assert len(findings) == 1
    f = findings[0]
    assert f.scanner == "gitleaks"
    assert f.rule_id == "generic-api-key"
    assert f.file_path == "config/settings.py"
    assert f.line == 8
    assert f.severity is Severity.HIGH  # secrets are treated as high


def test_only_empty_array_is_clean() -> None:
    for invalid in ("", "   ", "null"):
        with pytest.raises(ScannerOutputError):
            gitleaks_runner.parse_output(invalid)
    assert gitleaks_runner.parse_output("[]") == []


def test_parse_malformed_raises() -> None:
    with pytest.raises(ScannerOutputError):
        gitleaks_runner.parse_output("{not json")


def test_parse_wrong_shape_raises() -> None:
    with pytest.raises(ScannerOutputError):
        gitleaks_runner.parse_output(json.dumps({"findings": []}))


@pytest.fixture(autouse=True)
def _trusted_version(monkeypatch):
    monkeypatch.setattr(
        gitleaks_runner, "run_process",
        lambda *a, **k: ProcessOutput(0, gitleaks_runner.GITLEAKS_VERSION, ""),
    )


def _scan_result(command, records, status):
    report_path = command[command.index("--report-path") + 1]
    with open(report_path, "w", encoding="utf-8") as fh:
        json.dump(records, fh)
    return status


def test_run_clean_exit_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gitleaks_runner, "_scan", lambda command, **kw: _scan_result(command, [], 0))
    assert gitleaks_runner.run("path") == []


def test_run_findings_exit_one(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_scan(command, *, timeout):
        assert "--redact=100" in command and "dir" in command
        return _scan_result(command, _SAMPLE, 1)

    monkeypatch.setattr(gitleaks_runner, "_scan", _fake_scan)
    findings = gitleaks_runner.run("path")
    assert len(findings) == 1
    assert findings[0].rule_id == "generic-api-key"
    assert findings[0].message == "Potential secret detected"


def test_run_missing_binary_is_distinct(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(*a, **k):
        raise ScannerNotFoundError("gitleaks", "binary not found")

    monkeypatch.setattr(gitleaks_runner, "run_process", _raise)
    monkeypatch.setattr(gitleaks_runner.shutil, "which", lambda _: None)
    with pytest.raises(ScannerNotFoundError):
        gitleaks_runner.run("path")


def test_run_error_exit_code_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        gitleaks_runner,
        "_scan",
        lambda *a, **k: 2,
    )
    with pytest.raises(ScannerExecutionError):
        gitleaks_runner.run("path")


def test_missing_report_never_means_clean(monkeypatch):
    monkeypatch.setattr(gitleaks_runner, "_scan", lambda *a, **kw: 0)
    with pytest.raises(ScannerOutputError, match="could not be read"):
        gitleaks_runner.run("path")


def test_failed_scan_keeps_safe_partial_records(monkeypatch):
    monkeypatch.setattr(gitleaks_runner, "_scan", lambda command, **kw: _scan_result(command, _SAMPLE, 2))
    with pytest.raises(ScannerOutputError) as caught:
        gitleaks_runner.run("path")
    assert len(caught.value.partial_findings) == 1


def test_report_size_is_bounded(monkeypatch):
    monkeypatch.setattr(gitleaks_runner, "MAX_REPORT_BYTES", 2)
    monkeypatch.setattr(gitleaks_runner, "_scan", lambda command, **kw: _scan_result(command, _SAMPLE, 1))
    with pytest.raises(ScannerOutputError, match="output limit"):
        gitleaks_runner.run("path")


def test_process_timeout_does_not_expose_scanner_output(monkeypatch):
    import subprocess
    from backend.tools.results import ScannerTimeoutError

    def expire(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 1, output="synthetic private diagnostics")

    monkeypatch.setattr(gitleaks_runner.subprocess, "run", expire)
    with pytest.raises(ScannerTimeoutError, match="deadline"):
        gitleaks_runner.run("path", timeout=1)

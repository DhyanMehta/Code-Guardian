import json
import subprocess
import sys

import pytest

from backend.tools.results import ScannerExecutionError, ScannerOutputError
from backend.tools.sandbox_evidence import (
    MAX_FILE_BYTES,
    MAX_OUTPUT_BYTES,
    BanditSnapshot,
    validate_bandit_output,
)


def snapshot(files):
    return BanditSnapshot.create(124, "a" * 40, files)


@pytest.mark.parametrize("path", ["../sample.py", "/sample.py", "a//sample.py", "a\\sample.py", ".git/sample.py"])
def test_snapshot_rejects_noncanonical_paths(path):
    with pytest.raises(ValueError):
        snapshot({path: b"x = 1\n"})


def test_snapshot_bounds_and_identity():
    with pytest.raises(ValueError):
        snapshot({"fixture.py": b"x" * (MAX_FILE_BYTES + 1)})
    with pytest.raises(ValueError):
        snapshot({"a.py": b"x", "A.py": b"x"})
    assert snapshot({"a.py": b"x", "b.py": b"y"}).digest == snapshot({"b.py": b"y", "a.py": b"x"}).digest
    assert snapshot({"a.py": b"x"}).digest != snapshot({"a.py": b"y"}).digest


@pytest.mark.parametrize(("source", "expected"), [
    (b"def constant():\n    return 1\n", []),
    (b"def demo(value):\n    assert value\n", ["B101"]),
])
def test_real_bandit_scans_only_the_synthetic_fixture(tmp_path, source, expected):
    workspace = snapshot({"fixture.py": source})
    (tmp_path / "fixture.py").write_bytes(source)
    scan = subprocess.run(
        [sys.executable, "-m", "bandit", "fixture.py", "-f", "json", "-q"],
        cwd=tmp_path, capture_output=True, check=False, timeout=20,
    )
    findings = validate_bandit_output(workspace, scan.returncode, scan.stdout)
    assert [finding.rule_id for finding in findings] == expected
    assert all(finding.file_path == "fixture.py" and finding.line == 2 for finding in findings)


@pytest.mark.parametrize(("status", "output", "error"), [
    (0, b"invalid", ScannerOutputError),
    (0, b"x" * (MAX_OUTPUT_BYTES + 1), ScannerOutputError),
    (1, b'{"results":[],"errors":[]}', ScannerOutputError),
    (2, b"", ScannerExecutionError),
], ids=["invalid-json", "oversized-output", "inconsistent-exit", "failed-process"])
def test_scan_failure_is_never_a_clean_result(status, output, error):
    with pytest.raises(error):
        validate_bandit_output(snapshot({"fixture.py": b"x = 1"}), status, output)


def test_coverage_error_preserves_validated_findings_and_discards_raw_error():
    workspace = snapshot({"fixture.py": b"x = 1"})
    row = dict(filename="./fixture.py", line_number=1, test_id="B101", issue_severity="LOW")
    output = json.dumps({"results": [row], "errors": [{"reason": "untrusted error"}]}).encode()
    with pytest.raises(ScannerOutputError, match="incomplete") as caught:
        validate_bandit_output(workspace, 1, output)
    assert len(caught.value.partial_findings) == 1
    assert "untrusted error" not in str(caught.value)

    row["filename"] = "other.py"
    output = json.dumps({"results": [row], "errors": []}).encode()
    with pytest.raises(ScannerOutputError, match="outside"):
        validate_bandit_output(workspace, 1, output)

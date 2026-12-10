"""Check that a new synthetic credential still fails the release secret gate."""

import argparse
from pathlib import Path
import secrets
import subprocess
from tempfile import TemporaryDirectory


def verify(scanner: Path, config: Path, ignore: Path) -> None:
    with TemporaryDirectory(prefix="codeguardian-secret-check-") as directory:
        repo = Path(directory)

        def git(*args: str) -> None:
            subprocess.run(
                ["git", "-c", "user.name=Secret gate test", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", *args],
                cwd=repo, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

        def check(expected: int, *args: str) -> None:
            result = subprocess.run(
                [str(scanner), *args, "--exit-code=42", "--redact=100", "--no-banner",
                 "--ignore-gitleaks-allow", "--config", str(config), "--gitleaks-ignore-path", str(ignore)],
                cwd=repo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
            )
            if result.returncode != expected:
                raise RuntimeError(f"Gitleaks fixture {args[0]} returned {result.returncode}; expected {expected}.")

        git("init", "--quiet")
        relative = "scripts/e2e/_path_probe.py"
        probe = repo / relative
        probe.parent.mkdir(parents=True)
        probe.write_text("# Safe fixture baseline\n", encoding="utf-8")
        git("add", relative)
        git("commit", "--quiet", "-m", "Fixture baseline")
        check(0, "dir", ".")

        # Generated locally for this invocation. No issuer, fixed token or account.
        probe.write_text(f'api_key = "{secrets.token_urlsafe(32)}"\n', encoding="utf-8")
        git("add", relative)
        check(42, "dir", ".")
        check(42, "git", "--staged", ".")
        git("commit", "--quiet", "-m", "Synthetic detector regression")
        check(42, "git", "--log-opts=HEAD^..HEAD", ".")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scanner", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument("ignore", type=Path)
    options = parser.parse_args()
    verify(options.scanner.resolve(), options.config.resolve(), options.ignore.resolve())
    print("Gitleaks accepted the baseline and rejected a new fixture in directory, staged and history scans.")

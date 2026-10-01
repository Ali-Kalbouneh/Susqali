"""The shared local/CI fast gate. Fails at the first unsuccessful command."""

import subprocess
import sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    commands = [
        [sys.executable, "-m", "ruff", "format", "--check", "."],
        [sys.executable, "-m", "ruff", "check", "."],
        [sys.executable, "-m", "mypy"],
        [sys.executable, "-m", "pytest", "--cov=susqali", "--cov-report=term-missing"],
        [sys.executable, "scripts/secret_scan.py"],
        [sys.executable, "-m", "susqali.app.cli", "check-config"],
        [sys.executable, "-m", "susqali.app.cli", "check-research-config"],
        [sys.executable, "-m", "susqali.app.cli", "audit-mappings"],
        [
            sys.executable,
            "-m",
            "susqali.app.cli",
            "replay",
            "tests/fixtures/replay/foundation-v1.jsonl",
        ],
    ]
    for command in commands:
        print("RUN:", " ".join(command[1:]), flush=True)
        result = subprocess.run(command, cwd=root, check=False)
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Install only the built wheel in a temporary environment and verify CLI replay."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


def verify_wheel_sources(root: Path, wheel: Path) -> None:
    """Reject a stale build before its smoke test can report success."""
    source = root / "src" / "susqali"
    expected = {
        "susqali/" + path.relative_to(source).as_posix(): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file() and (path.suffix == ".py" or path.name == "py.typed")
    }
    with zipfile.ZipFile(wheel) as archive:
        packaged = {
            name: archive.read(name)
            for name in archive.namelist()
            if name.startswith("susqali/") and (name.endswith(".py") or name.endswith("py.typed"))
        }
    if not expected or packaged != expected:
        raise SystemExit("Built wheel does not match package sources; rebuild it")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uv", default="uv")
    args = parser.parse_args(argv)
    uv = str(Path(args.uv).resolve()) if "/" in args.uv else str(args.uv)
    root = Path(__file__).resolve().parents[1]
    wheels = list((root / "dist").glob("susqali-*.whl"))
    if len(wheels) != 1:
        raise SystemExit("Expected exactly one project wheel in dist")
    verify_wheel_sources(root, wheels[0])
    baseline = json.loads((root / "tests/baselines/foundation-v1.json").read_text())
    with tempfile.TemporaryDirectory(prefix="susqali-wheel-") as directory:
        work = Path(directory)
        environment = work / "venv"
        subprocess.run(
            [
                uv,
                "venv",
                "--no-cache",
                "--offline",
                "--no-python-downloads",
                "--python",
                sys.executable,
                str(environment),
            ],
            cwd=work,
            check=True,
        )
        executable = environment / (
            "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        )
        requirements = work / "runtime-requirements.txt"
        subprocess.run(
            [
                uv,
                "export",
                "--locked",
                "--no-dev",
                "--no-emit-project",
                "--format",
                "requirements-txt",
                "--output-file",
                str(requirements),
            ],
            cwd=root,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                uv,
                "pip",
                "install",
                "--no-cache",
                "--require-hashes",
                "--python",
                str(executable),
                "--requirements",
                str(requirements),
            ],
            cwd=work,
            check=True,
        )
        subprocess.run(
            [
                uv,
                "pip",
                "install",
                "--offline",
                "--no-cache",
                "--no-deps",
                "--python",
                str(executable),
                str(wheels[0]),
            ],
            cwd=work,
            check=True,
        )
        console = executable.parent / ("susqali.exe" if sys.platform == "win32" else "susqali")
        subprocess.run(
            [
                str(executable),
                "-I",
                "-c",
                "import susqali.research.artifacts; import susqali.research.replay; "
                "import susqali.research.mining; import susqali.research.challengers; "
                "import susqali.research.temporal",
            ],
            cwd=work,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                str(console),
                "--config",
                str(root / "config/defaults.toml"),
                "--risk",
                str(root / "config/risk.toml"),
                "check-config",
            ],
            cwd=work,
            check=True,
            capture_output=True,
        )
        checked_research = subprocess.run(
            [
                str(console),
                "--config",
                str(root / "config/defaults.toml"),
                "--risk",
                str(root / "config/risk.toml"),
                "check-research-config",
                "--policy",
                str(root / "config/research.toml"),
            ],
            cwd=work,
            check=True,
            capture_output=True,
            text=True,
        )
        research = json.loads(checked_research.stdout)
        if research["research_config"]["order_submission_available"] is not False:
            raise SystemExit("Wheel research configuration crossed its offline boundary")
        checked_canary = subprocess.run(
            [
                str(console),
                "--config",
                str(root / "config/defaults.toml"),
                "--risk",
                str(root / "config/risk.toml"),
                "check-canary-policy",
                "--policy",
                str(root / "config/canary.toml"),
            ],
            cwd=work,
            check=True,
            capture_output=True,
            text=True,
        )
        canary = json.loads(checked_canary.stdout)["canary_policy"]
        if (
            canary["order_submission_available"] is not False
            or canary["maximum_order_notional"] != "100"
            or canary["maximum_gross_exposure"] != "1000"
        ):
            raise SystemExit("Wheel canary policy differs from approved first-run caps")
        command = [
            str(executable),
            "-I",
            "-m",
            "susqali.app.cli",
            "--config",
            str(root / "config/defaults.toml"),
            "--risk",
            str(root / "config/risk.toml"),
            "replay",
            str(root / "tests/fixtures/replay/foundation-v1.jsonl"),
        ]
        first = subprocess.run(command, cwd=work, capture_output=True, text=True, check=True)
        second = subprocess.run(command, cwd=work, capture_output=True, text=True, check=True)
        result = json.loads(first.stdout)
        if (
            first.stdout != second.stdout
            or result["result_sha256"] != baseline["result_sha256"]
            or result["input_sha256"] != baseline["input_sha256"]
        ):
            raise SystemExit("Wheel replay differs from baseline")
        # Live mode must be rejected by the installed artifact as well as source tests.
        env = dict(os.environ, BOT_MODE="live")
        denied = subprocess.run(
            command, cwd=work, env=env, capture_output=True, text=True, check=False
        )
        if denied.returncode != 2 or json.loads(denied.stdout)["event"] != "validation_failed":
            raise SystemExit("Wheel failed to reject live mode")
    print("Fresh wheel environment: replay baseline, repeated process run, and live rejection PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Small, offline commit-boundary guard; not a comprehensive DLP detector.

Scan tracked files and non-ignored new files. Report only paths/rule names/line
numbers, never matching credential values. Runtime captures must remain ignored.
"""

import re
import subprocess
from pathlib import Path

RULES = {
    "private_key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"),
    "aws_access_key": re.compile(rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "github_token": re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "assigned_secret": re.compile(
        rb"(?im)^[ \t]*(?:[A-Z_]*(?:API_KEY|API_SECRET|PASSWORD|PRIVATE_KEY|PASSPHRASE))"
        rb"[ \t]*=[ \t]*[\"']?[A-Za-z0-9/+_=.-]{20,}"
    ),
}
PRIVATE_PARTS = {".aws", "secrets", "credentials", ".venv", ".bootstrap-venv"}
PRIVATE_SUFFIXES = {".pem", ".key", ".p8", ".p12", ".pfx", ".db", ".sqlite", ".sqlite3"}


def findings(path: Path, content: bytes) -> list[str]:
    """Return safe descriptions; useful independently for synthetic regression tests."""
    issues = []
    if (
        any(part in PRIVATE_PARTS for part in path.parts)
        or (path.name.startswith(".env") and path.name != ".env.example")
        or path.suffix in PRIVATE_SUFFIXES
        or ".tfstate" in path.name
        or path.parts[:2] in (("data", "raw"), ("data", "private"), ("data", "runtime"))
    ):
        issues.append(f"{path}: forbidden_private_file")
    for name, pattern in RULES.items():
        for match in pattern.finditer(content):
            line = content[: match.start()].count(b"\n") + 1
            issues.append(f"{path}:{line}: {name}")
    return issues


def scan(root: Path) -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    issues = []
    for name in sorted(set(result.stdout.decode().split("\0")) - {""}):
        path = root / name
        if path.is_symlink():
            issues.append(f"{name}: symlink_requires_review")
        elif path.is_file():
            issues.extend(findings(Path(name), path.read_bytes()))
    return issues


def main() -> int:
    issues = scan(Path(__file__).resolve().parents[1])
    if issues:
        print("\n".join(issues))
        return 1
    print("Secret boundary scan passed (tracked and non-ignored new files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

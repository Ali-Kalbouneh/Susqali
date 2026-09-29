from pathlib import Path

from scripts.secret_scan import findings


def test_scanner_redacts_matches() -> None:
    key = b"AKIA" + b"A" * 16
    content = b"hello\n" + key
    result = findings(Path("sample.txt"), content)
    assert result == ["sample.txt:2: aws_access_key"]
    assert key.decode() not in str(result)


def test_forbidden_files_and_examples() -> None:
    for path in (
        ".env",
        ".env.production",
        "secrets/key.txt",
        "key.pem",
        "state.tfstate",
        "data/raw/account.json",
        "data/runtime/account.json",
    ):
        assert findings(Path(path), b"")
    assert not findings(Path(".env.example"), b"SUSQ_API_KEY=\n")
    assert not findings(Path(".env.example"), b"POLYMARKET_API_KEY=\nPOLYMARKET_API_SECRET=\n")
    assert not findings(Path("tests/fixtures/public.json"), b'{"hello": "world"}')


def test_private_key_and_assignment_patterns() -> None:
    marker = b"-----BEGIN " + b"PRIVATE KEY-----"
    assert "private_key" in findings(Path("sample.txt"), marker)[0]
    assignment = b"SUSQ_API_KEY=" + b"x" * 32
    assert "assigned_secret" in findings(Path("sample.txt"), assignment)[0]

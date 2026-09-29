"""Deterministic property checks and an offline default for every test."""

import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
from hypothesis import settings

settings.register_profile("deterministic", derandomize=True, max_examples=200, print_blob=True)
settings.load_profile("deterministic")


@pytest.fixture
def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def deny(*args: object, **kwargs: object) -> None:
        raise AssertionError("Unit/integration tests must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket.socket, "connect_ex", deny)
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.delenv("BOT_MODE", raising=False)
    yield

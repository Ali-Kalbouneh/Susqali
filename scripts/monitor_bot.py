"""Refresh a private local dashboard through existing AWS SSM access.

Run from the repository: .venv/bin/python scripts/monitor_bot.py
Monitoring reads journals only. The explicit Stop trading button activates the
existing remote HALT files and stops trading services; it cannot resume trading.
"""

from __future__ import annotations

import argparse
import base64
import hmac
import json
import os
import secrets
import shlex
import subprocess
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

from susqali.operations.dashboard import render_dashboard, worker_snapshot

PROJECT = Path(__file__).resolve().parents[1]


class MonitorError(RuntimeError):
    pass


def request_halt(instance: str, profile: str, region: str) -> str:
    """Only called by an authenticated local button press; never during monitoring."""
    command = """set -eu
install -m 600 -o susqali -g susqali /dev/null /var/lib/susqali/live-ececbfe/HALT
install -m 600 -o susqali -g susqali /dev/null /var/lib/susqali/trading/HALT
systemctl stop susqali-first-live-stage.service susqali-trading.service
"""
    result = _aws(
        [
            "ssm",
            "send-command",
            "--instance-ids",
            instance,
            "--document-name",
            "AWS-RunShellScript",
            "--comment",
            "Operator dashboard kill switch: halt new trading and stop controllers",
            "--parameters",
            json.dumps({"commands": [command], "executionTimeout": ["120"]}),
        ],
        profile,
        region,
    )
    return str(result["Command"]["CommandId"])


class DashboardServer(ThreadingHTTPServer):
    """Loopback-only UI, strict origin/host and per-process CSRF token."""

    daemon_threads = True

    def __init__(
        self, port: int, instance: str, profile: str, region: str, *, worker: bool = False
    ) -> None:
        self.token = secrets.token_urlsafe(32)
        self.snapshot: dict[str, Any] | None = None
        self.kill_request = "idle"
        self.lock = threading.Lock()
        self.instance, self.profile, self.region = instance, profile, region
        self.worker = worker
        super().__init__(("127.0.0.1", port), DashboardHandler)
        self.origin = f"http://127.0.0.1:{self.server_port}"

    def update(self, snapshot: dict[str, Any]) -> None:
        with self.lock:
            self.snapshot = snapshot
            units = snapshot.get("services", {})
            halts = snapshot.get("halt_files", {})
            stopped = all(
                units.get(unit) in {"inactive", "failed"}
                for unit in ("susqali-first-live-stage.service", "susqali-trading.service")
            ) and all(halts.get(name) is True for name in ("live-ececbfe", "trading"))
            if self.kill_request in {"requested", "confirmed", "unconfirmed"} and stopped:
                self.kill_request = "confirmed"
            elif self.kill_request == "confirmed" and not stopped:
                self.kill_request = "unconfirmed"

    def halt(self) -> None:
        try:
            if getattr(self, "worker", False):
                stopped = subprocess.run(
                    ["sudo", "-n", "/usr/local/sbin/susqali-dashboard-halt"],
                    capture_output=True,
                    timeout=130,
                    check=False,
                )
                if stopped.returncode:
                    raise MonitorError("worker_stop_unconfirmed")
                return  # The observer must still confirm markers and stopped services.
            command = request_halt(self.instance, self.profile, self.region)
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                time.sleep(2)
                try:
                    result = _aws(
                        [
                            "ssm",
                            "get-command-invocation",
                            "--command-id",
                            command,
                            "--instance-id",
                            self.instance,
                        ],
                        self.profile,
                        self.region,
                    )
                except MonitorError:
                    continue  # Invocation publication/transport may lag the stop request.
                if result["Status"] == "Success":
                    return  # A fresh observer snapshot must still confirm both HALT files/stops.
                if result["Status"] not in {"Pending", "InProgress", "Delayed"}:
                    raise MonitorError("halt_not_confirmed")
            with self.lock:
                if self.kill_request != "confirmed":
                    self.kill_request = "unconfirmed"
        except (MonitorError, KeyError, TypeError, OSError, subprocess.TimeoutExpired):
            with self.lock:
                if self.kill_request != "confirmed":
                    self.kill_request = "failed"


class DashboardHandler(BaseHTTPRequestHandler):
    server: DashboardServer

    def log_message(self, format: str, *args: object) -> None:
        """Never log local tokens, headers, or account values."""

    def _respond(self, status: int, payload: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; "
            "script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(payload)

    def _host_valid(self) -> bool:
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def _owner(self) -> bool:
        return (
            not getattr(self.server, "worker", False)
            or self.headers.get("X-Susqali-Role") == "owner"
        )

    def do_GET(self) -> None:
        if not self._host_valid() or self.path != "/":
            self._respond(404, b"Not found", "text/plain")
            return
        if getattr(self.server, "worker", False) and self.headers.get("X-Susqali-Role") not in {
            "owner",
            "viewer",
        }:
            self._respond(403, b"Authentication proxy required", "text/plain")
            return
        with self.server.lock:
            snapshot = self.server.snapshot
            request = self.server.kill_request
        if snapshot is None:
            self._respond(
                503, b"Waiting for the first AWS snapshot. Reload in a few seconds.", "text/plain"
            )
            return
        view = dict(snapshot, kill_request=request)
        if self._owner():
            view["control_token"] = self.server.token
        page = render_dashboard(view).encode()
        self._respond(200, page, "text/html; charset=utf-8")

    def do_POST(self) -> None:
        if (
            not self._host_valid()
            or not self._owner()
            or self.path != "/halt"
            or self.headers.get("Origin") != self.server.origin
            or self.headers.get("Content-Length") != "0"
            or not hmac.compare_digest(
                self.headers.get("X-Susqali-Control", "").encode(), self.server.token.encode()
            )
        ):
            self._respond(403, b"Forbidden", "text/plain")
            return
        with self.server.lock:
            if self.server.kill_request not in {"requested", "confirmed"}:
                self.server.kill_request = "requested"
                threading.Thread(target=self.server.halt, daemon=True).start()
        self._respond(202, b'{"status":"requested"}', "application/json")


def _aws(arguments: list[str], profile: str, region: str) -> dict[str, Any]:
    try:
        result = subprocess.run(
            [
                "aws",
                *arguments,
                "--profile",
                profile,
                "--region",
                region,
                "--output",
                "json",
                "--no-cli-pager",
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if result.returncode:
            raise MonitorError("AWS request failed; check the Susqali login and connectivity")
        value = json.loads(result.stdout)
        if not isinstance(value, dict):
            raise MonitorError("AWS response invalid")
        return value
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise MonitorError("AWS request unavailable") from None


def fetch_snapshot(instance: str, profile: str, region: str) -> dict[str, Any]:
    source = (PROJECT / "src/susqali/operations/dashboard.py").read_bytes()
    # The pinned worker already provides these project types. Run a read-only
    # projection in memory; do not install code or alter its trading release.
    encoded = base64.b64encode(source).decode("ascii")
    remote = (
        "import base64,json\n"
        f"exec(compile(base64.b64decode({encoded!r}),'monitor_snapshot','exec'))\n"
        "print(json.dumps(worker_snapshot(),separators=(',',':')))\n"
    )
    command = "sudo -u susqali /opt/susqali/releases/95d2671/.venv/bin/python -c " + shlex.quote(
        remote
    )
    sent = _aws(
        [
            "ssm",
            "send-command",
            "--instance-ids",
            instance,
            "--document-name",
            "AWS-RunShellScript",
            "--comment",
            "Private read-only dashboard journal snapshot; no venue requests",
            "--parameters",
            json.dumps({"commands": [command], "executionTimeout": ["30"]}),
        ],
        profile,
        region,
    )
    command_id = sent["Command"]["CommandId"]
    deadline = time.monotonic() + 50
    while time.monotonic() < deadline:
        time.sleep(2)
        try:
            result = _aws(
                [
                    "ssm",
                    "get-command-invocation",
                    "--command-id",
                    command_id,
                    "--instance-id",
                    instance,
                ],
                profile,
                region,
            )
        except MonitorError:
            # SSM can take a moment to publish an invocation after acceptance.
            continue
        if result["Status"] in {"Pending", "InProgress", "Delayed"}:
            continue
        if result["Status"] != "Success":
            raise MonitorError("Worker snapshot failed; trading was not changed")
        try:
            snapshot = json.loads(result["StandardOutputContent"])
            if snapshot["schema_version"] != 1:
                raise ValueError
            return dict(snapshot)
        except (ValueError, KeyError, TypeError):
            raise MonitorError("Worker snapshot invalid or truncated") from None
    raise MonitorError("Worker snapshot timed out")


def write_page(output: Path, snapshot: dict[str, Any]) -> None:
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if output.is_symlink():
        raise MonitorError("Dashboard output cannot be a symlink")
    temporary = output.parent / f".dashboard-{uuid4().hex}.tmp"
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as stream:
            stream.write(render_dashboard(snapshot))
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", default="i-01a732b665c6c4eec")
    parser.add_argument("--profile", default="Susqali")
    parser.add_argument("--region", default="us-east-2")
    parser.add_argument("--interval", type=int, default=30)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--worker",
        action="store_true",
        help="Read journals on EC2; requires the authenticated local reverse proxy",
    )
    parser.add_argument(
        "--output", type=Path, default=PROJECT / "data/runtime/dashboard/index.html"
    )
    args = parser.parse_args(argv)
    if not 30 <= args.interval <= 3600:
        parser.error("Refresh interval must be between 30 and 3600 seconds")
    print(f"Dashboard: {args.output.resolve()}", flush=True)
    print("Keep running for updates; Ctrl-C stops monitoring, not the trading bot.", flush=True)
    server = None
    if not args.once:
        server = DashboardServer(
            args.port, args.instance, args.profile, args.region, worker=args.worker
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"Open {server.origin}/ — Stop trading activates the remote kill switch.", flush=True)
    last: dict[str, Any] | None = None
    try:
        while True:
            started = time.monotonic()
            try:
                snapshot = (
                    worker_snapshot()
                    if args.worker
                    else fetch_snapshot(args.instance, args.profile, args.region)
                )
                write_page(args.output, snapshot)
                last = snapshot
                if server:
                    server.update(snapshot)
                print("Dashboard snapshot refreshed", flush=True)
            except MonitorError as error:
                if last is None:
                    last = {
                        "schema_version": 1,
                        "captured_at": datetime.now(UTC).isoformat(),
                        "services": {},
                        "mode": "worker unavailable",
                        "runtime": "unknown",
                        "halt": None,
                        "account": None,
                        "decisions": [],
                        "feeds": [],
                        "errors": [],
                    }
                failed = dict(last, errors=[*last["errors"], str(error)])
                write_page(args.output, failed)
                if server:
                    server.update(failed)
                print(str(error), flush=True)
                if args.once:
                    return 1
            if args.once:
                return 0
            time.sleep(max(1, args.interval - (time.monotonic() - started)))
    except KeyboardInterrupt:
        return 0
    finally:
        if server:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())

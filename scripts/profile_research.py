"""Bounded synthetic research profile, not a production throughput/soak benchmark."""

import json
import tempfile
import tracemalloc
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import perf_counter

from susqali.research.artifacts import ResearchArtifactStore
from susqali.research.replay import replay_research
from susqali.simulation.recorded import load_bot_recording
from tests.replay.test_bot_recording import COSTS
from tests.unit.test_challengers import models


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    original = root / "tests/fixtures/replay/bot-v1.jsonl"
    rows = [json.loads(line) for line in original.read_text().splitlines()]
    last_at = datetime.fromisoformat(rows[-1]["at"])
    extra = [
        dict(
            rows[-1],
            event_id=f"profile:{index}",
            at=(last_at + timedelta(seconds=index + 1)).isoformat(),
        )
        for index in range(985)
    ]
    with tempfile.TemporaryDirectory(prefix="susqali-research-profile-") as directory:
        path = Path(directory)
        recording = path / "synthetic.jsonl"
        recording.write_text("\n".join(json.dumps(row, sort_keys=True) for row in [*rows, *extra]))
        events, _ = load_bot_recording(recording)
        champion, _ = models(events)
        tracemalloc.start()
        started = perf_counter()
        report = replay_research(recording, champion, starting_balance=Decimal(100000), costs=COSTS)
        replay_seconds = perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        started = perf_counter()
        identity = ResearchArtifactStore(path / "artifacts").append(report)
        persistence_seconds = perf_counter() - started
        artifact_bytes = (path / "artifacts" / f"{identity}.json").stat().st_size
    print(
        json.dumps(
            {
                "scope": (
                    "1000 synthetic events; two fills, then settled no-ops; "
                    "not busy-market capacity"
                ),
                "unique_events": len(report.replay.snapshots),
                "replay_seconds": replay_seconds,
                "peak_traced_bytes": peak,
                "artifact_persistence_seconds": persistence_seconds,
                "artifact_bytes": artifact_bytes,
                "orders_submitted": report.replay.orders_submitted,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()

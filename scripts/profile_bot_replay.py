"""Local synthetic replay profile; not a venue throughput or production soak claim."""

import json
import tempfile
import tracemalloc
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from time import perf_counter

from susqali.domain.values import Identifier
from susqali.execution.state_store import SQLiteStateStore
from susqali.simulation.recorded import load_bot_recording
from susqali.simulation.runner import persist_bot_replay, run_bot_recording
from tests.replay.test_bot_recording import COSTS, policy


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    events, _ = load_bot_recording(root / "tests/fixtures/replay/bot-v1.jsonl")
    extra = tuple(
        replace(
            events[-1],
            event_id=Identifier(f"soak:{index}"),
            at=events[-1].at + timedelta(seconds=index + 1),
        )
        for index in range(985)
    )
    tracemalloc.start()
    started = perf_counter()
    result = run_bot_recording(
        (*events, *extra), (policy(),), starting_balance=Decimal(100000), costs=COSTS
    )
    replay_seconds = perf_counter() - started
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    with tempfile.TemporaryDirectory(prefix="susqali-profile-") as directory:
        path = Path(directory)
        started = perf_counter()
        persist_bot_replay(result, SQLiteStateStore(path / "state.sqlite3"))
        persistence_seconds = perf_counter() - started
        disk_bytes = sum(item.stat().st_size for item in path.iterdir())
    print(
        json.dumps(
            {
                "scope": "synthetic local 1000-event profile; 2 orders plus settled no-ops",
                "unique_events": len(result.snapshots),
                "replay_seconds": replay_seconds,
                "peak_traced_bytes": peak,
                "persistence_seconds": persistence_seconds,
                "disk_bytes": disk_bytes,
                "orders_submitted": result.orders_submitted,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()

"""Local diagnostics only; there is deliberately no trading/start-server command."""

import argparse
import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import NoReturn

from susqali.operations.config import ConfigurationError, load_config
from susqali.research.mappings import MappingArtifactError, audit_mappings
from susqali.simulation.replay import ReplayError, load_replay, replay


class _SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        """Avoid argparse echoing accidentally supplied secrets on invalid input."""
        self.exit(2, "Invalid command arguments; use --help for supported options.\n")


def main(argv: list[str] | None = None) -> int:
    """Run an offline diagnostic; error output never includes input values."""
    parser = _SafeArgumentParser(description="Susqali offline research foundation")
    parser.add_argument("--config", type=Path, default=Path("config/defaults.toml"))
    parser.add_argument("--risk", type=Path, default=Path("config/risk.toml"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check-config", help="Validate public config and display its hash")
    mapping = commands.add_parser("audit-mappings", help="Check research JSON/CSV consistency")
    mapping.add_argument("--registry", type=Path, default=Path("config/market_mappings.json"))
    mapping.add_argument("--csv", type=Path, default=Path("research/market_mappings.csv"))
    replay_command = commands.add_parser("replay", help="Replay synthetic canonical quotes offline")
    replay_command.add_argument("path", type=Path)
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config, args.risk, environ=os.environ)
        result: dict[str, object] = {
            "event": "configuration_validated",
            "config": config.public_summary(),
            "config_hash": config.config_hash,
        }
        if args.command == "audit-mappings":
            result["event"] = "mapping_artifacts_validated"
            result["audit"] = asdict(audit_mappings(args.registry, args.csv))
        elif args.command == "replay":
            events, input_hash = load_replay(args.path)
            replay_result = replay(events, config)
            result["event"] = "replay_completed"
            result["input_sha256"] = input_hash
            result["result"] = asdict(replay_result)
            result["result_sha256"] = replay_result.digest()
        print(json.dumps(result, sort_keys=True))
    except (ConfigurationError, MappingArtifactError, ReplayError):
        print(json.dumps({"event": "validation_failed", "reason": "invalid_or_unreadable_input"}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Local diagnostics only; there is deliberately no trading/start-server command."""

import argparse
import asyncio
import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import NoReturn

from susqali.adapters.kalshi.auth import KalshiAuthenticationError
from susqali.adapters.polymarket.discovery import PolymarketDiscoveryError
from susqali.adapters.public_http import PublicHttpTransport, PublicReadError
from susqali.adapters.streaming import StreamError
from susqali.app.polymarket_stream import probe_polymarket_stream
from susqali.app.public_probe import probe_public_references
from susqali.app.streams import probe_streams
from susqali.operations.config import ConfigurationError, load_config
from susqali.operations.research_config import load_research_config
from susqali.operations.secrets import SecretReadError
from susqali.research.artifacts import ResearchArtifactError, ResearchArtifactStore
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
    research = commands.add_parser(
        "check-research-config", help="Validate public offline research inputs"
    )
    research.add_argument("--policy", type=Path, default=Path("config/research.toml"))
    inspect = commands.add_parser(
        "inspect-research", help="Verify an offline research artifact checksum"
    )
    inspect.add_argument("digest")
    inspect.add_argument("--directory", type=Path, default=Path("artifacts/research"))
    mapping = commands.add_parser("audit-mappings", help="Check research JSON/CSV consistency")
    mapping.add_argument("--registry", type=Path, default=Path("config/market_mappings.json"))
    mapping.add_argument("--csv", type=Path, default=Path("research/market_mappings.csv"))
    replay_command = commands.add_parser("replay", help="Replay synthetic canonical quotes offline")
    replay_command.add_argument("path", type=Path)
    probe = commands.add_parser("probe-public", help="Read public reference metadata and YES book")
    probe.add_argument("--polymarket-market-id", required=True)
    probe.add_argument("--kalshi-ticker", required=True)
    streams = commands.add_parser(
        "probe-streams", help="Bounded authenticated AL-02 market-data WebSocket pilot"
    )
    streams.add_argument("--secret-name", default="proj/Susqali")
    streams.add_argument("--profile", default="Susqali")
    streams.add_argument("--region", default="us-east-2")
    streams.add_argument("--duration", type=int, default=30)
    poly_stream = commands.add_parser(
        "probe-polymarket-stream", help="Bounded public AL-02 market-data WebSocket pilot"
    )
    poly_stream.add_argument("--duration", type=int, default=30)
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config, args.risk, environ=os.environ)
        result: dict[str, object] = {
            "event": "configuration_validated",
            "config": config.public_summary(),
            "config_hash": config.config_hash,
        }
        if args.command == "probe-polymarket-stream":
            stream = asyncio.run(probe_polymarket_stream(duration_seconds=args.duration))
            result.update(
                event="public_stream_probe_completed",
                streams=[stream.summary()],
                shadow_ready=False,
            )
        elif args.command == "probe-streams":
            result.update(
                asyncio.run(
                    probe_streams(
                        secret_name=args.secret_name,
                        profile=args.profile,
                        region=args.region,
                        duration_seconds=args.duration,
                    )
                )
            )
        elif args.command == "probe-public":
            result.update(
                probe_public_references(
                    PublicHttpTransport(),
                    polymarket_market_id=args.polymarket_market_id,
                    kalshi_ticker=args.kalshi_ticker,
                )
            )
        elif args.command == "check-research-config":
            research_config = load_research_config(args.policy)
            result["event"] = "research_configuration_validated"
            result["research_config"] = research_config.public_summary()
            result["research_config_hash"] = research_config.config_hash
        elif args.command == "inspect-research":
            # Do not print arbitrary artifact fields: checksum verification is
            # not provenance authentication or permission to echo embedded data.
            ResearchArtifactStore(args.directory).read(args.digest)
            result["event"] = "research_artifact_verified"
            result["artifact_digest"] = args.digest
            result["authority"] = "research"
            result["promotion_available"] = False
            result["provenance_authenticated"] = False
        elif args.command == "audit-mappings":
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
    except (
        ConfigurationError,
        MappingArtifactError,
        ReplayError,
        ResearchArtifactError,
        PublicReadError,
        SecretReadError,
        StreamError,
        KalshiAuthenticationError,
        PolymarketDiscoveryError,
    ):
        print(json.dumps({"event": "validation_failed", "reason": "invalid_or_unreadable_input"}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

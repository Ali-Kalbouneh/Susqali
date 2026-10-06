"""Diagnostics and an explicitly enabled bounded production trading session."""

import argparse
import asyncio
import json
import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import NoReturn

from susqali.adapters.kalshi.auth import KalshiAuthenticationError
from susqali.adapters.kalshi.discovery import KalshiDiscoveryError
from susqali.adapters.polymarket.discovery import PolymarketDiscoveryError
from susqali.adapters.public_http import PublicHttpTransport, PublicReadError
from susqali.adapters.streaming import StreamError, utc_now
from susqali.adapters.susq.account_retry import RetryingAccountReads
from susqali.adapters.susq.catalog import read_tournament_catalog
from susqali.adapters.susq.competition_stream import run_competition_stream
from susqali.adapters.susq.http import TournamentReadTransport
from susqali.adapters.susq.prices import read_competition_prices
from susqali.adapters.susq.readonly import SusqContractError
from susqali.adapters.susq.realtime import SusqRealtimeError, tournament_identity
from susqali.app.account_probe import probe_account
from susqali.app.canary_startup import check_canary_startup
from susqali.app.capture import capture_live
from susqali.app.captured_shadow import replay_captured
from susqali.app.competition_capture import CompetitionSourceCapture
from susqali.app.polymarket_stream import probe_polymarket_stream
from susqali.app.production import run_production_bot
from susqali.app.public_probe import probe_public_references
from susqali.app.rule_probe import probe_rules
from susqali.app.streams import probe_streams
from susqali.execution.cancellation import CancellationError
from susqali.execution.intent_store import IntentStoreError, SQLiteIntentStore
from susqali.execution.state_store import SQLiteStateStore, StateStoreError
from susqali.operations.canary_config import load_canary_policy
from susqali.operations.capture_markets import load_capture_markets
from susqali.operations.competition_markets import competition_coverage, load_competition_markets
from susqali.operations.config import ConfigurationError, load_config
from susqali.operations.health import check_health
from susqali.operations.leaderboard import load_monitor_config, observe_leaderboard
from susqali.operations.research_config import load_research_config
from susqali.operations.secrets import SecretReadError, load_aws_api_credential
from susqali.research.artifacts import ResearchArtifactError, ResearchArtifactStore
from susqali.research.mappings import MappingArtifactError, audit_mappings
from susqali.simulation.bot import BotSimulationError
from susqali.simulation.replay import ReplayError, load_replay, replay
from susqali.storage.archive import archive_journal, restore_archive
from susqali.storage.decisions import DecisionJournalError
from susqali.storage.live import JournalError, LiveJournal
from susqali.storage.source import SourceJournal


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
    canary = commands.add_parser(
        "check-canary-policy", help="Validate agreed first-run caps without trading"
    )
    canary.add_argument("--policy", type=Path, default=Path("config/canary.toml"))
    bot = commands.add_parser("run-bot", help="Connect live feeds and existing order controller")
    bot.add_argument("--execute", action="store_true", help="Enable the bounded first live order")
    bot.add_argument(
        "--repeated-trading",
        action="store_true",
        help="Use verified holdings for repeated decisions; submission still requires --execute",
    )
    bot.add_argument("--duration", type=int, default=300)
    bot.add_argument("--market-id", action="append", dest="market_ids")
    bot.add_argument("--directory", type=Path, default=Path("data/runtime/bot"))
    bot.add_argument("--secret-name", default="proj/Susqali")
    bot.add_argument("--profile", default="Susqali")
    bot.add_argument("--region", default="us-east-2")
    bot.add_argument("--instance-role", action="store_true")
    health = commands.add_parser(
        "check-health", help="Fail-closed local worker heartbeat/disk check"
    )
    health.add_argument("directory", type=Path)
    account = commands.add_parser(
        "probe-account", help="Read-only scoped cash/orders/fills consistency check"
    )
    account.add_argument("--secret-name", default="proj/Susqali")
    account.add_argument("--profile", default="Susqali")
    account.add_argument("--region", default="us-east-2")
    account.add_argument("--instance-role", action="store_true")
    account.add_argument("--economic", action="store_true")
    account.add_argument("--parallel", action="store_true")
    account.add_argument("--reconcile-initial", action="store_true")
    account.add_argument("--verify-purchases", action="store_true")
    account.add_argument("--intents", type=Path, help="Join purchases to a private intent journal")
    account.add_argument("--state", type=Path)
    startup = commands.add_parser(
        "probe-startup", help="Recover orders and verify fresh linked cash; no trading"
    )
    startup.add_argument("--secret-name", default="proj/Susqali")
    startup.add_argument("--profile", default="Susqali")
    startup.add_argument("--region", default="us-east-2")
    startup.add_argument("--instance-role", action="store_true")
    startup.add_argument("--state", type=Path, required=True)
    standings = commands.add_parser(
        "monitor-leaderboard", help="Read-only tournament rank and P&L gaps"
    )
    standings.add_argument("--secret-name", default="proj/Susqali")
    standings.add_argument("--profile", default="Susqali")
    standings.add_argument("--region", default="us-east-2")
    standings.add_argument("--instance-role", action="store_true")
    standings.add_argument("--policy", type=Path, default=Path("config/competition.toml"))
    standings.add_argument("--directory", type=Path, default=Path("data/runtime/leaderboard"))
    standings.add_argument(
        "--samples", type=int, default=1, help="Bounded repeated readings (1-12)"
    )
    catalog = commands.add_parser(
        "probe-competition", help="Check every Susquehanna competition market"
    )
    catalog.add_argument("--secret-name", default="proj/Susqali")
    catalog.add_argument("--profile", default="Susqali")
    catalog.add_argument("--region", default="us-east-2")
    catalog.add_argument("--instance-role", action="store_true")
    catalog.add_argument("--stream", action="store_true")
    catalog.add_argument("--continuous", action="store_true")
    catalog.add_argument("--source-directory", type=Path)
    catalog.add_argument(
        "--prices", action="store_true", help="Check tournament-scoped bulk prices"
    )
    catalog.add_argument("--duration", type=int, default=300)
    rules = commands.add_parser("probe-rules", help="Fresh identity/rule checks without approval")
    rules.add_argument("--market-id", action="append", dest="market_ids")
    rules.add_argument("--secret-name", default="proj/Susqali")
    rules.add_argument("--profile", default="Susqali")
    rules.add_argument("--region", default="us-east-2")
    rules.add_argument("--instance-role", action="store_true")
    rules.add_argument("--structure", action="store_true")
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
    capture = commands.add_parser("capture-live", help="Durable bounded read-only market capture")
    capture.add_argument("--duration", type=int, default=300)
    capture.add_argument("--continuous", action="store_true")
    capture.add_argument("--whole-competition", action="store_true")
    capture.add_argument("--market-id", action="append", dest="market_ids")
    capture.add_argument("--directory", type=Path, default=Path("data/runtime/capture"))
    capture.add_argument("--secret-name", default="proj/Susqali")
    capture.add_argument("--profile", default="Susqali")
    capture.add_argument("--instance-role", action="store_true")
    capture.add_argument("--region", default="us-east-2")
    capture.add_argument("--policy", type=Path, default=Path("config/research.toml"))
    journal = commands.add_parser("verify-journal", help="Verify a captured canonical hash chain")
    journal.add_argument("path", type=Path)
    source_journal = commands.add_parser(
        "verify-source", help="Verify private sanitized source evidence without displaying bodies"
    )
    source_journal.add_argument("path", type=Path)
    archive = commands.add_parser(
        "archive-journal", help="Verified local compressed journal bundle"
    )
    archive.add_argument("path", type=Path)
    archive.add_argument("destination", type=Path)
    archive.add_argument("--source-evidence", type=Path)
    restore = commands.add_parser(
        "restore-journal", help="Verify and restore a local journal bundle"
    )
    restore.add_argument("path", type=Path)
    restore.add_argument("destination", type=Path)
    shadow = commands.add_parser(
        "replay-capture", help="Blocked shadow replay of canonical journal"
    )
    shadow.add_argument("path", type=Path)
    shadow.add_argument("--policy", type=Path, default=Path("config/research.toml"))
    args = parser.parse_args(argv)
    try:
        if args.command == "run-bot":
            result = asyncio.run(
                run_production_bot(
                    directory=args.directory,
                    market_ids=tuple(args.market_ids or ("318", "319")),
                    duration_seconds=args.duration,
                    secret_name=args.secret_name,
                    profile=None if args.instance_role else args.profile,
                    region=args.region,
                    submission_enabled=args.execute,
                    repeated_trading=args.repeated_trading,
                )
            )
            print(json.dumps(result, sort_keys=True))
            return 0 if result["orders_reconciled"] and result["evaluations"] else 2
        config = load_config(args.config, args.risk, environ=os.environ)
        result = {
            "event": "configuration_validated",
            "config": config.public_summary(),
            "config_hash": config.config_hash,
        }
        if args.command == "check-canary-policy":
            policy = load_canary_policy(args.policy)
            result.update(
                event="canary_policy_validated",
                canary_policy=policy.public_summary(),
                canary_policy_hash=policy.configuration_hash,
            )
        elif args.command == "archive-journal":
            if not args.path.is_file():
                raise JournalError("journal_missing")
            result.update(
                event="journal_archived",
                archive_sha256=archive_journal(
                    args.path, args.destination, source_evidence=args.source_evidence
                ),
            )
        elif args.command == "verify-source":
            if not args.path.is_file():
                raise JournalError("source_missing")
            count, digest = SourceJournal(args.path).verify()
            result.update(event="source_verified", source_records=count, source_chain_sha256=digest)
        elif args.command == "restore-journal":
            count, digest = restore_archive(args.path, args.destination)
            result.update(event="journal_restored", events=count, chain_sha256=digest)
        elif args.command == "check-health":
            result.update(check_health(args.directory, at=utc_now()))
            print(json.dumps(result, sort_keys=True))
            return 0 if result["healthy"] else 2
        elif args.command in (
            "probe-account",
            "probe-startup",
            "probe-rules",
            "probe-competition",
            "monitor-leaderboard",
        ):
            if args.command == "probe-account" and (
                (
                    (args.reconcile_initial or args.verify_purchases)
                    and (not args.economic or args.state is None)
                )
                or (
                    not (args.reconcile_initial or args.verify_purchases) and args.state is not None
                )
                or (args.reconcile_initial and args.verify_purchases)
                or (args.intents is not None and not args.verify_purchases)
            ):
                raise SusqContractError("invalid_seed_reconciliation_request")
            credential = load_aws_api_credential(
                secret_name=args.secret_name,
                profile=None if getattr(args, "instance_role", False) else args.profile,
                region=args.region,
                field_name="Susquehanna_API_KEY_ID",
            )
            reader = TournamentReadTransport(credential)
            if args.command == "probe-startup":
                startup_result = check_canary_startup(reader, args.state, clock=utc_now)
                result.update(startup_result.public_summary())
                print(json.dumps(result, sort_keys=True))
                return 0 if startup_result.linked_account_fresh else 2
            elif args.command == "monitor-leaderboard":
                monitor_policy = load_monitor_config(args.policy)
                if (
                    not 1 <= args.samples <= 12
                    or (args.samples - 1) * monitor_policy.poll_interval_seconds > 3600
                ):
                    raise ConfigurationError("leaderboard_monitor_duration_invalid")
                for index in range(args.samples):
                    if index:
                        time.sleep(monitor_policy.poll_interval_seconds)
                    result.update(
                        observe_leaderboard(
                            reader, monitor_policy, clock=utc_now, directory=args.directory
                        )
                    )
                    if index < args.samples - 1:
                        print(json.dumps(result, sort_keys=True), flush=True)
            elif args.command == "probe-competition":
                if (args.continuous or args.source_directory is not None) and not args.stream:
                    raise ConfigurationError("competition_stream_required")
                competition_catalog = read_tournament_catalog(reader, "midterm-elections")
                watchlist = load_competition_markets()
                result.update(
                    competition_coverage(
                        competition_catalog,
                        watchlist,
                    )
                )
                if args.prices:
                    prices = read_competition_prices(
                        reader,
                        competition_catalog,
                        tournament_identity(credential, "midterm-elections"),
                    )
                    result["discovery_prices"] = {
                        "exchanges": len(prices),
                        "batches": (len(prices) + 99) // 100,
                        "two_sided": sum(p.bid is not None and p.ask is not None for p in prices),
                        "execution_depth_verified": False,
                        "source_freshness_verified": False,
                    }
                if args.stream:
                    identity = tournament_identity(credential, "midterm-elections")
                    competition_source = None
                    if args.source_directory is not None:
                        if not result["catalog_matches_registry"] or not watchlist:
                            raise ConfigurationError("competition_capture_scope_invalid")
                        competition_source = CompetitionSourceCapture(
                            args.source_directory,
                            code_revision=os.environ.get("SUSQALI_RELEASE_REVISION", ""),
                            registry_hash=watchlist[0].registry_sha256,
                            tournament_id=identity,
                        )
                    try:
                        stream_result = asyncio.run(
                            run_competition_stream(
                                credential,
                                competition_catalog,
                                identity,
                                duration_seconds=args.duration,
                                continuous=args.continuous,
                                on_source=(
                                    competition_source.append
                                    if competition_source is not None
                                    else lambda kind, raw, at, identifier, connection: None
                                ),
                            )
                        )
                    finally:
                        if competition_source is not None:
                            result["source_capture"] = competition_source.finish()
                    result["stream"] = stream_result
                    if not stream_result["initialization_complete"]:
                        print(json.dumps(result, sort_keys=True))
                        return 2
                if not result["catalog_matches_registry"]:
                    print(json.dumps(result, sort_keys=True))
                    return 2
            elif args.command == "probe-account":
                result.update(
                    probe_account(
                        RetryingAccountReads(reader),
                        economic=args.economic,
                        parallel=args.parallel,
                        seed_store=SQLiteStateStore(args.state) if args.reconcile_initial else None,
                        purchase_store=SQLiteStateStore(args.state)
                        if args.verify_purchases
                        else None,
                        intent_store=SQLiteIntentStore(args.intents)
                        if args.intents is not None
                        else None,
                    )
                )
            else:
                selected = load_capture_markets(
                    tuple(args.market_ids) if args.market_ids else ("318",)
                )
                result.update(
                    event="fresh_rule_checks_completed",
                    mapping_approved=False,
                    observations=[
                        probe_rules(
                            item,
                            PublicHttpTransport(kalshi_compatibility=True),
                            reader,
                            structure=args.structure,
                        )
                        for item in selected
                    ],
                )
        elif args.command == "capture-live":
            result.update(
                asyncio.run(
                    capture_live(
                        directory=args.directory,
                        duration_seconds=args.duration,
                        secret_name=args.secret_name,
                        profile=None if args.instance_role else args.profile,
                        region=args.region,
                        policy_path=args.policy,
                        market_ids=tuple(args.market_ids) if args.market_ids else ("318",),
                        continuous=args.continuous,
                        whole_competition=args.whole_competition,
                    )
                )
            )
        elif args.command in ("verify-journal", "replay-capture"):
            if not args.path.is_file():
                raise JournalError("journal_missing")
            count, digest = LiveJournal(args.path).verify()
            result.update(event="journal_verified", events=count, chain_sha256=digest)
            if args.command == "replay-capture":
                shadow_result = replay_captured(
                    LiveJournal(args.path).events(), load_research_config(args.policy)
                )
                result.update(
                    event="blocked_shadow_replayed",
                    decisions=len(shadow_result.decisions),
                    result_sha256=shadow_result.digest(),
                    mapping_approved=False,
                    hypothetical_account=True,
                    shadow_ready=False,
                )
        elif args.command == "probe-polymarket-stream":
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
        JournalError,
        StateStoreError,
        IntentStoreError,
        BotSimulationError,
        SusqContractError,
        SusqRealtimeError,
        KalshiDiscoveryError,
        ExceptionGroup,
        DecisionJournalError,
        CancellationError,
        ValueError,
    ):
        print(json.dumps({"event": "validation_failed", "reason": "invalid_or_unreadable_input"}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

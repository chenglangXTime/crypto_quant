"""CLI entry point for the Investment Advisor Agent."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Sequence

from crypto_quant.advisor import InvestmentAdvisorAgent
from crypto_quant.advisor.alerting import AlertStateStore
from crypto_quant.advisor.audit import AuditWriter
from crypto_quant.advisor.config import AgentConfig, load_agent_config
from crypto_quant.advisor.daily_brief import DailyBrief, DailyBriefGenerator
from crypto_quant.advisor.notification import build_notification_sink
from crypto_quant.advisor.scheduled_runner import ScheduledAdvisorRunner
from crypto_quant.advisor_validation.runner import parse_validation_end, run_validate


SUPPORTED_SYMBOLS = ("BTC/USDT", "ETH/USDT")


def non_negative_decimal(value: str) -> Decimal:
    """Parse a finite, non-negative decimal for manual portfolio input."""
    result = Decimal(value)
    if not result.is_finite() or result < 0:
        raise argparse.ArgumentTypeError("value must be finite and non-negative")
    return result


def brief_to_dict(brief: DailyBrief) -> dict[str, Any]:
    """Convert a daily brief without dropping any action-contract fields."""
    portfolio = brief.portfolio_section
    valuation_available = portfolio.valuation_status == "available"
    return {
        "analysis_run_id": brief.analysis_run_id,
        "rule_version": brief.rule_version,
        "timestamp": brief.timestamp.isoformat(),
        "market_summary": brief.market_summary,
        "symbols": [
            {
                "symbol": item.symbol,
                "price": str(item.price) if item.price is not None else None,
                "market_state": item.market_state,
                "action": item.advice_action,
                "confidence": str(item.advice_confidence),
                "current_position_pct": (
                    str(item.current_position)
                    if item.current_position is not None
                    else None
                ),
                "target_position_pct": (
                    str(item.target_position)
                    if item.target_position is not None
                    else None
                ),
                "valid_until": item.valid_until.isoformat(),
                "reason": item.reason,
                "trigger": item.trigger,
                "risk_level": item.risk_level,
                "invalidation_conditions": item.invalidation,
                "data_quality": item.data_quality,
                "quality_by_interval": item.quality_by_interval,
                "source_timestamps": {
                    key: value.isoformat() if value else None
                    for key, value in item.source_timestamps.items()
                },
                "source": item.source,
                "source_timestamp": (
                    item.source_timestamp.isoformat()
                    if item.source_timestamp
                    else None
                ),
            }
            for item in brief.symbol_sections
        ],
        "risk": {
            "level": brief.risk_section.overall_risk_level,
            "warnings": brief.risk_section.active_warnings,
            "data_quality_issues": brief.risk_section.data_quality_issues,
        },
        "portfolio": {
            "valuation_status": portfolio.valuation_status,
            "snapshot_recorded": portfolio.snapshot_recorded,
            "total_nav": (
                str(portfolio.total_nav) if valuation_available else None
            ),
            "cash_ratio": (
                str(portfolio.cash_ratio) if valuation_available else None
            ),
            "crypto_ratio": (
                str(portfolio.crypto_ratio) if valuation_available else None
            ),
            "strategy_ratio": (
                str(portfolio.strategy_ratio) if valuation_available else None
            ),
            "valuation_only_ratio": (
                str(portfolio.valuation_only_ratio)
                if valuation_available
                else None
            ),
            "total_unrealized_pnl": (
                str(portfolio.total_unrealized_pnl)
                if valuation_available
                else None
            ),
            "total_realized_pnl": str(portfolio.total_realized_pnl),
            "max_drawdown_pct": str(portfolio.max_drawdown_pct),
            "daily_drawdown_pct": str(portfolio.daily_drawdown_pct),
            "days_since_high": portfolio.days_since_high,
            "position_count": portfolio.position_count,
            "portfolio_issue_symbols": list(portfolio.portfolio_issue_symbols),
            "total_crypto_limit_exceeded": (
                portfolio.total_crypto_limit_exceeded
            ),
            "strategy_limit_symbols": list(portfolio.strategy_limit_symbols),
            "positions": [
                {
                    "symbol": item.symbol,
                    "role": item.role,
                    "quantity": str(item.quantity),
                    "avg_entry_price": str(item.avg_entry_price),
                    "current_price": (
                        str(item.current_price)
                        if item.current_price is not None
                        else None
                    ),
                    "market_value": (
                        str(item.market_value)
                        if item.market_value is not None
                        else None
                    ),
                    "cost_basis": str(item.cost_basis),
                    "unrealized_pnl": (
                        str(item.unrealized_pnl)
                        if item.unrealized_pnl is not None
                        else None
                    ),
                    "position_pct": (
                        str(item.position_pct)
                        if item.position_pct is not None
                        else None
                    ),
                    "quote_quality": item.quote_quality,
                    "quote_sources": list(item.quote_sources),
                    "quote_timestamp": (
                        item.quote_timestamp.isoformat()
                        if item.quote_timestamp is not None
                        else None
                    ),
                }
                for item in portfolio.positions
            ],
        },
        "action_summary": brief.action_summary,
    }


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser."""
    parser = argparse.ArgumentParser(description="Crypto Investment Advisor Agent (Read-Only)")
    parser.add_argument("--config", default="config/agent.yaml", help="Agent config file")
    parser.add_argument("--state-dir", default="state", help="State directory")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Daily brief command
    brief_parser = subparsers.add_parser("brief", help="Generate daily investment brief")
    brief_parser.add_argument("--output", "-o", help="Output file path (default: stdout)")
    brief_parser.add_argument("--format", choices=["markdown", "json"], default="markdown")

    # Quick check command
    check_parser = subparsers.add_parser("check", help="Quick check a single symbol")
    check_parser.add_argument("symbol", choices=SUPPORTED_SYMBOLS, default="BTC/USDT")
    check_parser.add_argument("--output", "-o", help="Output file path")

    # Position management
    pos_parser = subparsers.add_parser("position", help="Manage manual positions")
    pos_sub = pos_parser.add_subparsers(dest="pos_cmd", required=True)

    add_pos = pos_sub.add_parser("add", help="Add/update a position")
    add_pos.add_argument("symbol")
    add_pos.add_argument("quantity", type=non_negative_decimal)
    add_pos.add_argument("avg_price", type=non_negative_decimal)
    add_pos.add_argument("--notes", default="")

    rm_pos = pos_sub.add_parser("remove", help="Remove a position")
    rm_pos.add_argument("symbol")

    pos_sub.add_parser("list", help="List all positions")

    # Cash management
    cash_parser = subparsers.add_parser("cash", help="Set cash balance")
    cash_parser.add_argument("amount", type=non_negative_decimal)
    cash_parser.add_argument("--currency", choices=["USDT"], default="USDT")

    profile_parser = subparsers.add_parser(
        "profile", help="Manage local profile facts"
    )
    profile_sub = profile_parser.add_subparsers(dest="profile_cmd", required=True)
    profile_set = profile_sub.add_parser("set", help="Set retrospective profile facts")
    profile_set.add_argument("lifetime_invested", type=non_negative_decimal)
    profile_set.add_argument("lifetime_peak", type=non_negative_decimal)
    profile_sub.add_parser("show", help="Show retrospective profile facts")

    scheduled_parser = subparsers.add_parser(
        "scheduled", help="Run one launchd-friendly scheduled cycle"
    )
    scheduled_parser.add_argument("mode", choices=["daily", "event"])

    validation_parser = subparsers.add_parser(
        "validate", help="Run isolated read-only historical validation"
    )
    validation_sub = validation_parser.add_subparsers(dest="validate_command", required=True)
    fetch_validation = validation_sub.add_parser(
        "fetch", help="Fetch immutable public validation history"
    )
    fetch_validation.add_argument(
        "--from", dest="from_date", type=date.fromisoformat, required=True
    )
    fetch_validation.add_argument("--to", dest="to_date", type=parse_validation_end, required=True)
    run_validation = validation_sub.add_parser(
        "run", help="Run validation against an immutable dataset"
    )
    run_validation.add_argument("--dataset", required=True)
    show_validation = validation_sub.add_parser(
        "show", help="Show one existing local validation report"
    )
    show_validation.add_argument("reference")
    diagnose_validation = validation_sub.add_parser(
        "diagnose",
        help="Attribute a completed frozen advisor validation run",
    )
    diagnose_validation.add_argument("--run", required=True)
    show_diagnostic = validation_sub.add_parser(
        "diagnose-show",
        help="Show one existing local diagnostic report",
    )
    show_diagnostic.add_argument("reference")

    return parser


async def run_brief(agent: InvestmentAdvisorAgent, args: argparse.Namespace) -> dict[str, Any]:
    """Generate daily brief."""
    print("📊 Fetching market data and analyzing...", file=sys.stderr, flush=True)
    brief = await agent.run_daily_cycle()

    if args.format == "markdown":
        renderer = getattr(agent, "brief_generator", DailyBriefGenerator())
        output = renderer.render_markdown(brief)
    else:
        output = json.dumps(brief_to_dict(brief), indent=2, ensure_ascii=False)

    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(output)
        print(f"✅ Brief saved to: {args.output}", file=sys.stderr)
    else:
        print(output)

    return {"status": "success", "symbols_analyzed": len(brief.symbol_sections)}


async def run_check(agent: InvestmentAdvisorAgent, args: argparse.Namespace) -> dict[str, Any]:
    """Run quick check on a symbol."""
    if args.symbol not in agent.config.symbols:
        raise ValueError(f"unsupported symbol: {args.symbol}")

    print(f"🔍 Quick checking {args.symbol}...", file=sys.stderr, flush=True)
    result: dict[str, Any] = await agent.run_quick_check(args.symbol)

    output = json.dumps(result, indent=2, ensure_ascii=False)

    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(output)
        print(f"✅ Result saved to: {args.output}", file=sys.stderr)
    else:
        print(output)

    return result


def run_position(agent: InvestmentAdvisorAgent, args: argparse.Namespace) -> dict[str, Any]:
    """Manage positions."""
    if (
        args.pos_cmd in {"add", "remove"}
        and args.symbol not in agent.config.allowed_position_symbols
    ):
        raise ValueError(f"unsupported portfolio symbol: {args.symbol}")

    if args.pos_cmd == "add":
        agent.update_manual_position(
            args.symbol,
            args.quantity,
            args.avg_price,
        )
        print(f"✅ Position added: {args.symbol} {args.quantity} @ {args.avg_price}")
        return {"status": "added", "symbol": args.symbol}

    elif args.pos_cmd == "remove":
        if agent.portfolio.remove_position(args.symbol):
            print(f"✅ Position removed: {args.symbol}")
            return {"status": "removed", "symbol": args.symbol}
        else:
            print(f"❌ Position not found: {args.symbol}")
            return {"status": "not_found", "symbol": args.symbol}

    elif args.pos_cmd == "list":
        positions = agent.portfolio.manual_positions
        if not positions:
            print("📭 No positions recorded.")
            return {"positions": []}

        print("📋 Current Positions:")
        print("-" * 60)
        for sym, pos in positions.items():
            entry_date = pos.entry_date.date().isoformat() if pos.entry_date else "unknown"
            role = (
                "strategy"
                if sym in agent.config.strategy_symbols
                else "valuation_only"
            )
            print(
                f"  {sym} [{role}]: {pos.quantity} @ {pos.avg_entry_price} "
                f"(entry: {entry_date})"
            )
        print(f"\n💰 Cash: {agent.portfolio.cash} {agent.portfolio.quote_currency}")
        return {
            "positions": {
                sym: {
                    "quantity": str(pos.quantity),
                    "avg_price": str(pos.avg_entry_price),
                    "entry_date": (
                        pos.entry_date.date().isoformat()
                        if pos.entry_date
                        else None
                    ),
                    "role": (
                        "strategy"
                        if sym in agent.config.strategy_symbols
                        else "valuation_only"
                    ),
                }
                for sym, pos in positions.items()
            }
        }

    return {}


def run_cash(agent: InvestmentAdvisorAgent, args: argparse.Namespace) -> dict[str, Any]:
    """Set cash balance."""
    agent.set_cash_balance(args.amount)
    print(f"✅ Cash balance set: {args.amount} {args.currency}")
    return {"cash": args.amount, "currency": args.currency}


def run_profile(agent: InvestmentAdvisorAgent, args: argparse.Namespace) -> dict[str, Any]:
    """Manage retrospective profile facts without changing NAV history."""
    if args.profile_cmd == "set":
        agent.portfolio.set_profile(
            lifetime_invested=args.lifetime_invested,
            lifetime_peak=args.lifetime_peak,
        )

    profile = agent.portfolio.profile
    payload = {
        "lifetime_invested": (
            str(profile.lifetime_invested)
            if profile.lifetime_invested is not None
            else None
        ),
        "lifetime_peak": (
            str(profile.lifetime_peak)
            if profile.lifetime_peak is not None
            else None
        ),
    }
    print(json.dumps(payload, ensure_ascii=False))
    return payload


async def run_scheduled(
    agent: InvestmentAdvisorAgent,
    args: argparse.Namespace,
    config: AgentConfig,
    state_dir: Path,
) -> dict[str, Any]:
    """Run one scheduled cycle; launchd owns recurrence."""
    runner = ScheduledAdvisorRunner(
        agent=agent,
        sink=build_notification_sink(config.notification),
        state_store=AlertStateStore(state_dir / "advisor-alert-state.json"),
        notification_audit=AuditWriter(state_dir / "advisor-notifications.jsonl"),
        cooldown_hours=config.schedule.alert_cooldown_hours,
    )
    result = await runner.run(args.mode, now=datetime.now(timezone.utc))
    payload = {
        "status": "success",
        "mode": result.mode,
        "analysis_run_id": result.analysis_run_id,
        "alert_count": result.alert_count,
        "notification_status": (
            result.notification_result.status
            if result.notification_result is not None
            else "not_needed"
        ),
        "notification_error_code": (
            result.notification_result.error_code
            if result.notification_result is not None
            else None
        ),
    }
    print(json.dumps(payload, ensure_ascii=False))
    return payload


async def main_async(argv: Sequence[str] | None = None) -> dict[str, Any]:
    """Async main entry."""
    parser = build_parser()
    args = parser.parse_args(argv)

    state_dir = Path(args.state_dir)
    if (
        args.command == "validate"
        and args.validate_command in {"show", "diagnose-show"}
    ):
        return await run_validate(
            args,
            config=None,
            state_dir=state_dir,
        )

    config: AgentConfig = load_agent_config(args.config)
    if args.command == "validate":
        return await run_validate(args, config=config, state_dir=state_dir)

    agent = InvestmentAdvisorAgent(config, state_dir=state_dir)

    if args.command == "brief":
        result = await run_brief(agent, args)
    elif args.command == "check":
        result = await run_check(agent, args)
    elif args.command == "position":
        result = run_position(agent, args)
    elif args.command == "cash":
        result = run_cash(agent, args)
    elif args.command == "profile":
        result = run_profile(agent, args)
    elif args.command == "scheduled":
        result = await run_scheduled(agent, args, config, state_dir)
    else:
        parser.print_help()
        result = {}

    return result


def main() -> None:
    """CLI entry point."""
    result = asyncio.run(main_async())
    if result.get("verdict") == "INVALID_DATA":
        raise SystemExit(2)


if __name__ == "__main__":
    main()

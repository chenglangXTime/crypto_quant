"""CLI entry point for the Investment Advisor Agent."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from crypto_quant.advisor import InvestmentAdvisorAgent
from crypto_quant.advisor.config import AgentConfig, load_agent_config
from crypto_quant.advisor.daily_brief import DailyBrief, DailyBriefGenerator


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
                str(portfolio.total_nav)
                if portfolio.valuation_status == "available"
                else None
            ),
            "cash_ratio": (
                str(portfolio.cash_ratio)
                if portfolio.valuation_status == "available"
                else None
            ),
            "crypto_ratio": (
                str(portfolio.crypto_ratio)
                if portfolio.valuation_status == "available"
                else None
            ),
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
    add_pos.add_argument("symbol", choices=SUPPORTED_SYMBOLS)
    add_pos.add_argument("quantity", type=non_negative_decimal)
    add_pos.add_argument("avg_price", type=non_negative_decimal)
    add_pos.add_argument("--notes", default="")

    rm_pos = pos_sub.add_parser("remove", help="Remove a position")
    rm_pos.add_argument("symbol", choices=SUPPORTED_SYMBOLS)

    pos_sub.add_parser("list", help="List all positions")

    # Cash management
    cash_parser = subparsers.add_parser("cash", help="Set cash balance")
    cash_parser.add_argument("amount", type=non_negative_decimal)
    cash_parser.add_argument("--currency", choices=["USDT"], default="USDT")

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
    result = await agent.run_quick_check(args.symbol)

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
            print(f"  {sym}: {pos.quantity} @ {pos.avg_entry_price} (entry: {pos.entry_date.date()})")
        print(f"\n💰 Cash: {agent.portfolio.cash} {agent.portfolio.quote_currency}")
        return {"positions": {sym: {
            "quantity": str(pos.quantity),
            "avg_price": str(pos.avg_entry_price),
        } for sym, pos in positions.items()}}

    return {}


def run_cash(agent: InvestmentAdvisorAgent, args: argparse.Namespace) -> dict[str, Any]:
    """Set cash balance."""
    agent.set_cash_balance(args.amount)
    print(f"✅ Cash balance set: {args.amount} {args.currency}")
    return {"cash": args.amount, "currency": args.currency}


async def main_async() -> dict[str, Any]:
    """Async main entry."""
    parser = build_parser()
    args = parser.parse_args()

    config: AgentConfig = load_agent_config(args.config)
    agent = InvestmentAdvisorAgent(config, state_dir=Path(args.state_dir))

    if args.command == "brief":
        result = await run_brief(agent, args)
    elif args.command == "check":
        result = await run_check(agent, args)
    elif args.command == "position":
        result = run_position(agent, args)
    elif args.command == "cash":
        result = run_cash(agent, args)
    else:
        parser.print_help()
        result = {}

    return result


def main() -> None:
    """CLI entry point."""
    asyncio.run(main_async())


if __name__ == "__main__":
    main()

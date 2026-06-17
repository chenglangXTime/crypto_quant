"""Operator CLI for market snapshots, signal checks, paper trades, and live orders."""

from __future__ import annotations

import argparse
import asyncio
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from crypto_quant.config import load_config
from crypto_quant.enums import Side
from crypto_quant.trading.workbench import TradingWorkbench, default_state_store


def build_parser() -> argparse.ArgumentParser:
    """Build the command line parser.

    Returns:
        Configured argument parser.
    """
    parser = argparse.ArgumentParser(description="Crypto quantitative trading workbench")
    parser.add_argument("--config", default="config/live.yaml", help="Configuration file path")
    subparsers = parser.add_subparsers(dest="command", required=True)
    _add_market(subparsers)
    _add_signal(subparsers)
    _add_preflight(subparsers)
    _add_paper(subparsers)
    _add_paper_portfolio(subparsers)
    _add_run_once(subparsers)
    _add_test_order(subparsers)
    _add_live(subparsers)
    _add_account(subparsers)
    return parser


async def run_cli(args: argparse.Namespace) -> dict[str, Any]:
    """Run a CLI command.

    Args:
        args: Parsed command line arguments.

    Returns:
        JSON-serializable command result.
    """
    root = Path(__file__).resolve().parent
    cfg = load_config(root / args.config)
    workbench = TradingWorkbench(cfg, state_store=default_state_store(root))
    if args.command == "market":
        return await _market(workbench, args.symbols)
    if args.command == "signal":
        preview = await workbench.signal_preview(
            symbol=args.symbol,
            interval=args.interval,
            window=args.window,
            target_quote=Decimal(str(args.quote)),
        )
        return workbench.preview_to_dict(preview)
    if args.command == "preflight":
        report = await workbench.preflight_order(
            symbol=args.symbol,
            side=Side(args.side.upper()),
            quantity=_maybe_decimal(args.quantity),
            target_quote=_maybe_decimal(args.quote),
        )
        return workbench.preflight_to_dict(report)
    if args.command == "paper":
        return await workbench.paper_order(
            symbol=args.symbol,
            side=Side(args.side.upper()),
            quantity=_maybe_decimal(args.quantity),
            target_quote=_maybe_decimal(args.quote),
        )
    if args.command == "paper-portfolio":
        return await workbench.paper_portfolio(symbol=args.symbol)
    if args.command == "run-once":
        return await workbench.run_once(
            symbol=args.symbol,
            interval=args.interval,
            window=args.window,
            target_quote=Decimal(str(args.quote)),
            mode=args.mode,
            confirmed=args.confirm_live,
        )
    if args.command == "account":
        return {"balances": await workbench.live_account_balances()}
    if args.command == "test-order":
        return await workbench.submit_test_order(
            symbol=args.symbol,
            side=Side(args.side.upper()),
            quantity=_maybe_decimal(args.quantity),
            target_quote=_maybe_decimal(args.quote),
            confirmed=args.confirm_test,
        )
    if args.command == "live-order":
        return await workbench.submit_live_order(
            symbol=args.symbol,
            side=Side(args.side.upper()),
            quantity=_maybe_decimal(args.quantity),
            target_quote=_maybe_decimal(args.quote),
            confirmed=args.confirm_live,
        )
    raise ValueError(f"Unknown command: {args.command}")


def main() -> None:
    """CLI entry point."""
    args = build_parser().parse_args()
    print(json.dumps(asyncio.run(run_cli(args)), indent=2, sort_keys=True))


def _add_market(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser("market", help="Fetch latest external market snapshots")
    parser.add_argument("--symbols", nargs="+", default=["BTC/USDT"], help="Symbols to inspect")


def _add_signal(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser("signal", help="Preview live Donchian strategy signal")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--interval", default="1h")
    parser.add_argument("--window", type=int, default=20)
    parser.add_argument("--quote", default="100")


def _add_preflight(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser("preflight", help="Validate an order without sending it")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--side", choices=["BUY", "SELL"], required=True)
    parser.add_argument("--quantity")
    parser.add_argument("--quote")


def _add_paper(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser("paper", help="Execute a paper trade using live market price")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--side", choices=["BUY", "SELL"], required=True)
    parser.add_argument("--quantity")
    parser.add_argument("--quote")


def _add_paper_portfolio(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser("paper-portfolio", help="Show local paper-trading portfolio")
    parser.add_argument("--symbol", help="Optional symbol to mark to latest external price")


def _add_run_once(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser("run-once", help="Evaluate strategy once and optionally execute")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--interval", default="1h")
    parser.add_argument("--window", type=int, default=20)
    parser.add_argument("--quote", default="100")
    parser.add_argument("--mode", choices=["preview", "paper", "live"], default="preview")
    parser.add_argument("--confirm-live", action="store_true")


def _add_live(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser("live-order", help="Submit a live exchange order")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--side", choices=["BUY", "SELL"], required=True)
    parser.add_argument("--quantity")
    parser.add_argument("--quote")
    parser.add_argument("--confirm-live", action="store_true")


def _add_test_order(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser("test-order", help="Send a signed exchange test order")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--side", choices=["BUY", "SELL"], required=True)
    parser.add_argument("--quantity")
    parser.add_argument("--quote")
    parser.add_argument("--confirm-test", action="store_true")


def _add_account(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    subparsers.add_parser("account", help="Fetch signed exchange account free balances")


async def _market(workbench: TradingWorkbench, symbols: list[str]) -> dict[str, Any]:
    snapshots = []
    for symbol in symbols:
        snap = await workbench.market_snapshot(symbol)
        snapshots.append(
            {
                "symbol": snap.symbol,
                "exchange": snap.exchange,
                "last_price": str(snap.last_price),
                "bid_price": str(snap.bid_price),
                "ask_price": str(snap.ask_price),
                "spread": str(snap.spread),
                "volume_24h": str(snap.volume_24h),
                "quote_volume_24h": str(snap.quote_volume_24h),
                "price_change_pct_24h": str(snap.price_change_pct_24h),
                "timestamp": snap.timestamp.isoformat(),
                "source": snap.source,
            }
        )
    return {"snapshots": snapshots}


def _maybe_decimal(value: object | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


if __name__ == "__main__":
    main()

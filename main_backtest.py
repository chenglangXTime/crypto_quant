"""Run a Donchian momentum backtest on BTC/USDT 1h data."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from crypto_quant.backtest.engine import BacktestEngine
from crypto_quant.config import load_config
from crypto_quant.data.local import LocalReplayDataGateway
from crypto_quant.events import EventEngine
from crypto_quant.execution.adapters import SimulatedExchangeAdapter
from crypto_quant.execution.oms import OrderManagementSystem
from crypto_quant.execution.slippage import FeeSchedule, SlippageModel
from crypto_quant.portfolio.portfolio import Portfolio
from crypto_quant.risk.manager import RiskLimits, RiskManager
from crypto_quant.strategy.donchian import DonchianMomentumStrategy


async def run_backtest(config_path: str = "config/backtest.yaml") -> dict[str, object]:
    """Run the configured backtest.

    Args:
        config_path: Configuration file path.

    Returns:
        JSON-serializable backtest summary.
    """
    root = Path(__file__).resolve().parent
    cfg = load_config(root / config_path)
    data_path = root / cfg.data.csv_path
    event_engine = EventEngine()
    gateway = LocalReplayDataGateway(
        data_path,
        symbol=cfg.data.symbol,
        exchange=cfg.data.exchange,
        interval=cfg.data.interval,
    )
    portfolio = Portfolio(starting_cash=cfg.portfolio.starting_cash, quote_currency=cfg.portfolio.quote_currency)
    risk = RiskManager(
        RiskLimits(
            max_position_abs=cfg.risk.max_position_abs,
            max_position_nav_pct=cfg.risk.max_position_nav_pct,
            max_daily_drawdown_pct=cfg.risk.max_daily_drawdown_pct,
            max_total_drawdown_pct=cfg.risk.max_total_drawdown_pct,
            max_correlation=cfg.risk.max_correlation,
            order_limit_per_minute=cfg.risk.order_limit_per_minute,
        ),
        event_engine,
    )
    adapter = SimulatedExchangeAdapter(
        SlippageModel(cfg.execution.slippage_bps),
        FeeSchedule(cfg.execution.maker_fee_bps, cfg.execution.taker_fee_bps),
    )
    oms = OrderManagementSystem(adapter, event_engine)
    strategy = DonchianMomentumStrategy("donchian_btc_usdt", cfg.strategy.parameters)
    engine = BacktestEngine(
        data_gateway=gateway,
        symbols=[cfg.data.symbol],
        interval=cfg.data.interval,
        strategies=[strategy],
        portfolio=portfolio,
        risk_manager=risk,
        oms=oms,
        exchange_adapter=adapter,
        latency_ms=cfg.runtime.latency_ms,
    )
    result = await engine.run()
    final_nav = result.equity_curve[-1][1] if result.equity_curve else portfolio.nav()
    return {
        "final_nav": str(final_nav),
        "orders": len(result.orders),
        "fills": len(result.fills),
        "metrics": result.metrics,
        "monthly_returns": result.monthly_returns,
        "benchmark_return": result.benchmark_return,
    }


def main() -> None:
    """CLI entry point."""
    summary = asyncio.run(run_backtest())
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()


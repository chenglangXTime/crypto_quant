from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from crypto_quant.advisor.agent import InvestmentAdvisorAgent
from crypto_quant.advisor.config import load_agent_config
from crypto_quant.advisor.daily_brief import PortfolioBrief
from crypto_quant.advisor.data_quality import MarketSeries, QualityStatus
from crypto_quant.advisor.decision_core import (
    AdvisorDecisionCore,
    DecisionPortfolioState,
)
from crypto_quant.advisor.decision_diagnostics import AdvisorDecisionResult
from crypto_quant.advisor.market_state import (
    MarketState,
    MarketStateResult,
    MultiSymbolState,
    VolatilityLevel,
)
from crypto_quant.advisor.portfolio_tracker import PortfolioTracker
from crypto_quant.data.models import KlineData


NOW = datetime(2026, 7, 15, 8, 0, tzinfo=timezone.utc)


def _bars(symbol: str, interval: str) -> tuple[KlineData, ...]:
    step = {
        "1h": timedelta(hours=1),
        "4h": timedelta(hours=4),
        "1d": timedelta(days=1),
    }[interval]
    return tuple(
        KlineData(
            timestamp=NOW - step * (4 - index),
            symbol=symbol,
            exchange="FIXTURE",
            interval=interval,
            open=Decimal("100") + index,
            high=Decimal("102") + index,
            low=Decimal("99") + index,
            close=Decimal("101") + index,
            volume=Decimal("10"),
        )
        for index in range(5)
    )


def _batch(
    degraded: tuple[str, str] | None = None,
) -> dict[str, dict[str, MarketSeries]]:
    result: dict[str, dict[str, MarketSeries]] = {}
    for symbol in ("BTC/USDT", "ETH/USDT"):
        result[symbol] = {}
        for interval in ("1h", "4h", "1d"):
            bars = _bars(symbol, interval)
            status = (
                QualityStatus.STALE
                if degraded == (symbol, interval)
                else QualityStatus.GOOD
            )
            result[symbol][interval] = MarketSeries(
                symbol=symbol,
                interval=interval,
                bars=bars,
                status=status,
                issue_codes=("stale",) if status is QualityStatus.STALE else (),
                source="FIXTURE",
                source_timestamp=bars[-1].timestamp,
            )
    return result


def _market_states() -> MultiSymbolState:
    states = {
        symbol: MarketStateResult(
            symbol=symbol,
            state=MarketState.UPTREND,
            confidence=Decimal("0.80"),
            trend_direction="up",
            volatility=VolatilityLevel.LOW,
            volatility_pct=Decimal("0.01"),
            support_level=Decimal("95"),
            resistance_level=Decimal("110"),
            regime_duration_bars=5,
            data_quality="good",
        )
        for symbol in ("BTC/USDT", "ETH/USDT")
    }
    return MultiSymbolState(
        states=states,
        overall_sentiment="bullish",
        risk_level="low",
        correlation_warning=False,
        timestamp=NOW,
    )


def _portfolio_state() -> DecisionPortfolioState:
    return DecisionPortfolioState(
        current_positions={
            "BTC/USDT": Decimal("0.10"),
            "ETH/USDT": Decimal("0.20"),
        },
        crypto_ratio=Decimal("0.30"),
        valuation_only_ratio=Decimal("0"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        valuation_available=True,
        held_symbols=frozenset({"BTC/USDT", "ETH/USDT"}),
    )


def _portfolio_brief() -> PortfolioBrief:
    return PortfolioBrief(
        total_nav=Decimal("100000"),
        cash_ratio=Decimal("0.70"),
        crypto_ratio=Decimal("0.30"),
        total_unrealized_pnl=Decimal("0"),
        total_realized_pnl=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        daily_drawdown_pct=Decimal("0"),
        days_since_high=0,
        position_count=2,
    )


def test_decision_core_matches_live_agent_portfolio_decision(
    tmp_path: Path,
) -> None:
    config = load_agent_config("config/agent.yaml")
    agent = InvestmentAdvisorAgent(
        config,
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )
    batch = _batch()
    states = _market_states()
    positions = dict(_portfolio_state().current_positions)

    live = agent._generate_advice(
        states,
        batch,
        positions,
        _portfolio_brief(),
        None,
        NOW,
    )
    pure = AdvisorDecisionCore(config).generate(
        market_states=states,
        batch=batch,
        portfolio=_portfolio_state(),
        correlation=None,
        now=NOW,
        recent_pnls=(),
    )

    assert pure == live


def test_decision_core_never_increases_risk_when_quality_is_degraded() -> None:
    config = load_agent_config("config/agent.yaml")
    portfolio = _portfolio_state()

    result = AdvisorDecisionCore(config).generate(
        market_states=_market_states(),
        batch=_batch(degraded=("BTC/USDT", "4h")),
        portfolio=portfolio,
        correlation=None,
        now=NOW,
        recent_pnls=(),
    )

    assert result.symbol_advices["BTC/USDT"].target_position_pct <= (
        portfolio.current_positions["BTC/USDT"]
    )


def test_generate_with_diagnostics_preserves_exact_advice() -> None:
    config = load_agent_config("config/agent.yaml")
    core = AdvisorDecisionCore(config)
    kwargs = {
        "market_states": _market_states(),
        "batch": _batch(),
        "portfolio": _portfolio_state(),
        "correlation": None,
        "now": NOW,
        "recent_pnls": (),
    }

    result = core.generate_with_diagnostics(**kwargs)

    assert isinstance(result, AdvisorDecisionResult)
    assert result.advice == core.generate(**kwargs)
    assert set(result.symbols) == set(config.strategy_symbols)
    for symbol, diagnostic in result.symbols.items():
        assert diagnostic.symbol == symbol
        assert diagnostic.approved_target == result.advice.symbol_advices[
            symbol
        ].target_position_pct
        assert diagnostic.reason == result.advice.symbol_advices[symbol].reason


def test_decision_diagnostics_are_structured_not_reason_parsing() -> None:
    config = load_agent_config("config/agent.yaml")

    result = AdvisorDecisionCore(config).generate_with_diagnostics(
        market_states=_market_states(),
        batch=_batch(),
        portfolio=_portfolio_state(),
        correlation=Decimal("0.99"),
        now=NOW,
        recent_pnls=(),
    )

    assert all(
        isinstance(item.correlation_veto, bool)
        for item in result.symbols.values()
    )
    assert all(
        isinstance(item.risk_breaker, bool)
        for item in result.symbols.values()
    )
    assert all(
        isinstance(item.portfolio_cap_applied, bool)
        for item in result.symbols.values()
    )

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from crypto_quant.advisor_validation.contracts import BASE_COST, STARTING_NAV
from crypto_quant.advisor_validation.simulation import (
    AllocationDecision,
    ResearchPortfolio,
)
from crypto_quant.data.models import KlineData


UTC = timezone.utc
DECISION_TIME = datetime(2025, 1, 1, 4, tzinfo=UTC)


def _bar(
    symbol: str,
    price: str,
    timestamp: datetime,
) -> KlineData:
    value = Decimal(price)
    return KlineData(
        timestamp=timestamp,
        symbol=symbol,
        exchange="BINANCE_DATA",
        interval="1h",
        open=value,
        high=value,
        low=value,
        close=value,
        volume=Decimal("100"),
    )


def _decision(
    targets: dict[str, str],
    *,
    decision_time: datetime = DECISION_TIME,
    risk_increase_allowed: bool = True,
    enforce_advisor_limits: bool = True,
) -> AllocationDecision:
    normalized = {symbol: Decimal(value) for symbol, value in targets.items()}
    return AllocationDecision(
        advice_run_id="run-1",
        decision_time=decision_time,
        targets=normalized,
        reason_codes={symbol: "advisor_target" for symbol in normalized},
        risk_increase_allowed=risk_increase_allowed,
        enforce_advisor_limits=enforce_advisor_limits,
    )


def test_initial_portfolio_and_buy_use_delayed_open_with_adverse_costs() -> None:
    portfolio = ResearchPortfolio.initial()

    result = portfolio.rebalance(
        decision=_decision({"BTC/USDT": "0.30", "ETH/USDT": "0"}),
        fill_bars={
            "BTC/USDT": _bar(
                "BTC/USDT", "100", DECISION_TIME + timedelta(hours=1)
            )
        },
        scenario=BASE_COST,
    )

    assert portfolio.initial_nav == STARTING_NAV
    assert len(result.fills) == 1
    fill = result.fills[0]
    assert fill.advice_run_id == "run-1"
    assert fill.decision_time == DECISION_TIME
    assert fill.eligible_fill_time == DECISION_TIME + timedelta(hours=1)
    assert fill.target_pct == Decimal("0.30")
    assert fill.reference_price == Decimal("100")
    assert fill.fill_price == Decimal("100.0500")
    assert fill.fee == fill.executed_notional * BASE_COST.fee_rate
    assert fill.slippage_cost == Decimal("15.0000")
    assert fill.reason_code == "advisor_target"
    assert result.state.cash >= 0
    assert result.state.quantities["BTC/USDT"] == Decimal("300")
    assert result.audit.advice_count == 1
    assert result.audit.allocation_change_count == 1
    assert result.audit.turnover == fill.executed_notional / STARTING_NAV


def test_sells_execute_before_buys_and_realized_loss_enters_cooldown() -> None:
    portfolio = ResearchPortfolio.initial()
    first_fill_time = DECISION_TIME + timedelta(hours=1)
    portfolio.rebalance(
        decision=_decision({"BTC/USDT": "0.30", "ETH/USDT": "0"}),
        fill_bars={"BTC/USDT": _bar("BTC/USDT", "100", first_fill_time)},
        scenario=BASE_COST,
    )
    second_decision = DECISION_TIME + timedelta(hours=4)

    result = portfolio.rebalance(
        decision=_decision(
            {"BTC/USDT": "0", "ETH/USDT": "0.30"},
            decision_time=second_decision,
        ),
        fill_bars={
            "BTC/USDT": _bar(
                "BTC/USDT", "90", second_decision + timedelta(hours=1)
            ),
            "ETH/USDT": _bar(
                "ETH/USDT", "10", second_decision + timedelta(hours=1)
            ),
        },
        scenario=BASE_COST,
    )

    assert [fill.side for fill in result.fills] == ["sell", "buy"]
    assert result.state.average_costs["BTC/USDT"] == 0
    assert portfolio.realized_pnls[-1].pnl < 0
    assert portfolio.recent_realized_pnls(
        second_decision + timedelta(hours=2), hours=72
    ) == (portfolio.realized_pnls[-1].pnl,)


def test_benchmark_buys_share_limited_cash_proportionally() -> None:
    portfolio = ResearchPortfolio.initial()

    result = portfolio.rebalance(
        decision=_decision(
            {"BTC/USDT": "0.50", "ETH/USDT": "0.50"},
            enforce_advisor_limits=False,
        ),
        fill_bars={
            "BTC/USDT": _bar(
                "BTC/USDT", "100", DECISION_TIME + timedelta(hours=1)
            ),
            "ETH/USDT": _bar(
                "ETH/USDT", "10", DECISION_TIME + timedelta(hours=1)
            ),
        },
        scenario=BASE_COST,
    )

    assert [fill.symbol for fill in result.fills] == ["BTC/USDT", "ETH/USDT"]
    btc_reference = result.fills[0].quantity * result.fills[0].reference_price
    eth_reference = result.fills[1].quantity * result.fills[1].reference_price
    assert btc_reference == eth_reference
    assert result.state.cash >= 0


def test_advisor_targets_are_clipped_to_structural_caps_and_audited() -> None:
    portfolio = ResearchPortfolio.initial()

    result = portfolio.rebalance(
        decision=_decision({"BTC/USDT": "0.50", "ETH/USDT": "0.50"}),
        fill_bars={
            "BTC/USDT": _bar(
                "BTC/USDT", "100", DECISION_TIME + timedelta(hours=1)
            ),
            "ETH/USDT": _bar(
                "ETH/USDT", "10", DECISION_TIME + timedelta(hours=1)
            ),
        },
        scenario=BASE_COST,
    )

    assert result.applied_targets == {
        "BTC/USDT": Decimal("0.30"),
        "ETH/USDT": Decimal("0.30"),
    }
    assert result.audit.invalid_target_count == 1
    assert sum(result.applied_targets.values(), Decimal("0")) == Decimal("0.60")


def test_missing_exact_fill_bar_skips_change_without_using_another_bar() -> None:
    portfolio = ResearchPortfolio.initial()

    result = portfolio.rebalance(
        decision=_decision({"BTC/USDT": "0.30"}),
        fill_bars={
            "BTC/USDT": _bar(
                "BTC/USDT", "100", DECISION_TIME + timedelta(hours=2)
            )
        },
        scenario=BASE_COST,
    )

    assert result.fills == ()
    assert result.audit.skipped_fill_count == 1
    assert result.state.cash == STARTING_NAV


def test_degraded_decision_blocks_increase_and_records_safe_audit() -> None:
    portfolio = ResearchPortfolio.initial()

    result = portfolio.rebalance(
        decision=_decision(
            {"BTC/USDT": "0.30"},
            risk_increase_allowed=False,
        ),
        fill_bars={
            "BTC/USDT": _bar(
                "BTC/USDT", "100", DECISION_TIME + timedelta(hours=1)
            )
        },
        scenario=BASE_COST,
    )

    assert result.fills == ()
    assert result.audit.attempted_risk_increase_count == 1
    assert result.audit.blocked_risk_increase_count == 1
    assert result.audit.unsafe_risk_increase_count == 0


def test_decision_marks_track_running_and_shanghai_daily_drawdown() -> None:
    portfolio = ResearchPortfolio.initial()
    first = datetime(2025, 1, 1, 16, tzinfo=UTC)
    portfolio.mark(first, {"BTC/USDT": Decimal("100")})
    portfolio.rebalance(
        decision=_decision(
            {"BTC/USDT": "0.30"},
            decision_time=first,
        ),
        fill_bars={
            "BTC/USDT": _bar("BTC/USDT", "100", first + timedelta(hours=1))
        },
        scenario=BASE_COST,
    )

    point = portfolio.mark(
        first + timedelta(hours=4),
        {"BTC/USDT": Decimal("50")},
        market_states={"BTC/USDT": "下降趋势"},
        daily_sample=True,
    )
    risk = portfolio.risk_snapshot

    assert point.nav < STARTING_NAV
    assert risk.max_drawdown_pct > Decimal("0.15")
    assert risk.daily_drawdown_pct > Decimal("0.15")
    assert portfolio.daily_nav_points == (point,)

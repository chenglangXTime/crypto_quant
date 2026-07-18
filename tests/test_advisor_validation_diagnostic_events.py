from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

import crypto_quant.advisor_validation.diagnostic_events as diagnostic_events
from crypto_quant.advisor_validation.diagnostic_events import (
    DiagnosticEventError,
    build_holding_episodes,
    decision_category,
    fill_markout,
)
from crypto_quant.advisor_validation.diagnostic_trace import DecisionTrace
from crypto_quant.advisor_validation.simulation import SimulatedFill
from crypto_quant.data.models import KlineData


UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)
END = START + timedelta(hours=200)


def _bars() -> tuple[KlineData, ...]:
    return tuple(
        KlineData(
            timestamp=START + timedelta(hours=index),
            symbol="BTC/USDT",
            exchange="BINANCE_DATA",
            interval="1h",
            open=Decimal("100") + Decimal(index),
            high=Decimal("102") + Decimal(index),
            low=Decimal("99") + Decimal(index),
            close=Decimal("101") + Decimal(index),
            volume=Decimal("10"),
        )
        for index in range(200)
    )


def _fill(
    side: str,
    hour: int,
    quantity: str,
    target: str,
) -> SimulatedFill:
    reference = _bars()[hour].open
    multiplier = Decimal("1.0005") if side == "buy" else Decimal("0.9995")
    fill_price = reference * multiplier
    executed = Decimal(quantity) * fill_price
    return SimulatedFill(
        advice_run_id=f"advice-{hour}",
        symbol="BTC/USDT",
        side=side,
        decision_time=START + timedelta(hours=hour - 1),
        eligible_fill_time=START + timedelta(hours=hour),
        target_pct=Decimal(target),
        quantity=Decimal(quantity),
        reference_price=reference,
        fill_price=fill_price,
        executed_notional=executed,
        fee=executed * Decimal("0.001"),
        slippage_cost=abs(executed - Decimal(quantity) * reference),
        reason_code=f"{side}-{hour}",
    )


def _trace(
    fill: SimulatedFill,
    allocation: str,
    *,
    replay_label: str = "2025-H1",
) -> DecisionTrace:
    return DecisionTrace(
        replay_label=replay_label,
        scenario="base",
        advice_run_id=fill.advice_run_id,
        decision_time=fill.decision_time,
        symbol=fill.symbol,
        market_state="上升趋势",
        action="增加" if fill.side == "buy" else "减仓",
        allocation_before=Decimal(allocation),
        candidate_target=fill.target_pct,
        risk_target=fill.target_pct,
        approved_target=fill.target_pct,
        data_veto=False,
        valuation_veto=False,
        risk_breaker=False,
        correlation_veto=False,
        portfolio_cap_applied=False,
        reason=fill.reason_code,
    )


def _closed_fills() -> tuple[SimulatedFill, ...]:
    return (
        _fill("buy", 1, "1", "0.20"),
        _fill("buy", 12, "0.5", "0.30"),
        _fill("sell", 80, "0.75", "0.15"),
        _fill("sell", 120, "0.75", "0"),
    )


def _expected_net_cash_flow(fills: tuple[SimulatedFill, ...]) -> Decimal:
    sells = sum(
        (
            item.executed_notional - item.fee
            for item in fills
            if item.side == "sell"
        ),
        Decimal("0"),
    )
    buys = sum(
        (
            item.executed_notional + item.fee
            for item in fills
            if item.side == "buy"
        ),
        Decimal("0"),
    )
    return sells - buys


def test_fills_form_one_closed_episode_with_exact_cost_reconciliation() -> None:
    fills = _closed_fills()
    episodes = build_holding_episodes(
        replay_label="2025-H1",
        scenario="base",
        fills=fills,
        traces=tuple(
            _trace(fill, allocation)
            for fill, allocation in zip(
                fills,
                ("0", "0.20", "0.30", "0.15"),
                strict=True,
            )
        ),
        bars_by_symbol={"BTC/USDT": _bars()},
        replay_end=END,
    )

    assert len(episodes) == 1
    episode = episodes[0]
    assert episode.closed is True
    assert episode.entry_count == 1
    assert episode.add_count == 1
    assert episode.reduce_count == 1
    assert episode.exit_count == 1
    assert episode.fill_count == 4
    assert episode.net_pnl == _expected_net_cash_flow(fills)
    assert episode.total_fee == sum(
        (item.fill.fee for item in episode.fills),
        Decimal("0"),
    )
    assert episode.total_slippage == sum(
        (item.fill.slippage_cost for item in episode.fills),
        Decimal("0"),
    )


def test_open_episode_is_marked_without_synthetic_exit() -> None:
    fill = _fill("buy", 1, "1", "0.20")
    episode = build_holding_episodes(
        replay_label="continuous",
        scenario="base",
        fills=(fill,),
        traces=(_trace(fill, "0", replay_label="continuous"),),
        bars_by_symbol={"BTC/USDT": _bars()},
        replay_end=END,
    )[0]

    assert episode.closed is False
    assert episode.exit_count == 0
    assert episode.mark_price == _bars()[-1].close
    assert episode.max_allocation == Decimal("0.20")
    assert episode.average_allocation == Decimal("0.20")
    assert all(item.fill.side in {"buy", "sell"} for item in episode.fills)


@pytest.mark.parametrize("hours", (24, 72, 168))
def test_markout_uses_candle_closing_exactly_at_horizon(hours: int) -> None:
    fill = _fill("buy", 1, "1", "0.20")
    markout = fill_markout(fill, _bars(), hours=hours)
    expected_bar = next(
        bar
        for bar in _bars()
        if bar.timestamp
        == fill.eligible_fill_time + timedelta(hours=hours - 1)
    )

    assert markout.observation_close == expected_bar.close
    assert markout.hindsight_only is True


def test_missing_exact_markout_candle_is_unavailable_without_substitution() -> None:
    fill = _fill("buy", 1, "1", "0.20")
    missing = fill.eligible_fill_time + timedelta(hours=23)
    bars = tuple(bar for bar in _bars() if bar.timestamp != missing)

    markout = fill_markout(fill, bars, hours=24)

    assert markout.status == "unavailable"
    assert markout.observation_close is None


def test_sell_before_buy_is_rejected_with_stable_code() -> None:
    fill = _fill("sell", 80, "0.75", "0")

    with pytest.raises(DiagnosticEventError) as captured:
        build_holding_episodes(
            replay_label="2025-H1",
            scenario="base",
            fills=(fill,),
            traces=(_trace(fill, "0.15"),),
            bars_by_symbol={"BTC/USDT": _bars()},
            replay_end=END,
        )

    assert captured.value.code == "DIAGNOSTIC_INVALID_EVENT_CHAIN"


def test_episode_limit_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fills = (
        _fill("buy", 1, "1", "0.20"),
        _fill("sell", 80, "1", "0"),
    )
    monkeypatch.setattr(diagnostic_events, "MAX_DIAGNOSTIC_EPISODES", 0)

    with pytest.raises(DiagnosticEventError) as captured:
        build_holding_episodes(
            replay_label="2025-H1",
            scenario="base",
            fills=fills,
            traces=(
                _trace(fills[0], "0"),
                _trace(fills[1], "0.20"),
            ),
            bars_by_symbol={"BTC/USDT": _bars()},
            replay_end=END,
        )

    assert captured.value.code == "DIAGNOSTIC_EVENT_LIMIT_EXCEEDED"


def test_decision_category_never_parses_reason_text() -> None:
    fill = _fill("buy", 1, "1", "0.20")
    trace = _trace(fill, "0")
    misleading = DecisionTrace(
        replay_label=trace.replay_label,
        scenario=trace.scenario,
        advice_run_id=trace.advice_run_id,
        decision_time=trace.decision_time,
        symbol=trace.symbol,
        market_state=trace.market_state,
        action=trace.action,
        allocation_before=trace.allocation_before,
        candidate_target=trace.candidate_target,
        risk_target=trace.risk_target,
        approved_target=trace.approved_target,
        data_veto=trace.data_veto,
        valuation_veto=trace.valuation_veto,
        risk_breaker=trace.risk_breaker,
        correlation_veto=trace.correlation_veto,
        portfolio_cap_applied=trace.portfolio_cap_applied,
        reason="risk_breaker correlation_veto portfolio_cap",
    )

    assert decision_category(misleading) == "上升趋势:增加"

"""Deterministic holding episodes and hindsight-only fill markouts."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal, Mapping, Sequence

from crypto_quant.advisor_validation.diagnostic_trace import DecisionTrace
from crypto_quant.advisor_validation.simulation import SimulatedFill
from crypto_quant.data.models import KlineData


MAX_DIAGNOSTIC_EPISODES = 10_000
MARKOUT_HOURS = (24, 72, 168)


class DiagnosticEventError(Exception):
    """Stable failure raised for invalid diagnostic event evidence."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

    def to_public_dict(self) -> dict[str, str]:
        return {"error_code": self.code}


@dataclass(frozen=True, slots=True)
class FillMarkout:
    hours: int
    status: Literal["available", "unavailable"]
    observation_time: datetime
    observation_close: Decimal | None
    return_from_reference: Decimal | None
    hindsight_only: bool = True


@dataclass(frozen=True, slots=True)
class DiagnosticFill:
    fill: SimulatedFill
    markouts: tuple[FillMarkout, ...]


@dataclass(frozen=True, slots=True)
class EpisodeEvidence:
    replay_label: str
    scenario: str
    symbol: str
    start: datetime
    end: datetime
    duration_hours: Decimal
    closed: bool
    fills: tuple[DiagnosticFill, ...]
    fill_count: int
    entry_count: int
    add_count: int
    reduce_count: int
    exit_count: int
    gross_pnl: Decimal
    net_pnl: Decimal
    total_fee: Decimal
    total_slippage: Decimal
    gross_buy_notional: Decimal
    favorable_excursion: Decimal
    adverse_excursion: Decimal
    favorable_excursion_ratio: Decimal | None
    adverse_excursion_ratio: Decimal | None
    max_allocation: Decimal
    average_allocation: Decimal
    state_time_shares: Mapping[str, Decimal]
    decision_category_counts: Mapping[str, int]
    mark_price: Decimal | None


def fill_markout(
    fill: SimulatedFill,
    bars: Sequence[KlineData],
    *,
    hours: int,
) -> FillMarkout:
    """Return the exact close visible N hours after a fill, without fallback."""
    if hours not in MARKOUT_HOURS:
        raise ValueError("unsupported markout horizon")
    observation_time = fill.eligible_fill_time + timedelta(hours=hours)
    observation_open = observation_time - timedelta(hours=1)
    bar = next(
        (
            item
            for item in bars
            if item.symbol == fill.symbol
            and item.interval == "1h"
            and item.timestamp == observation_open
        ),
        None,
    )
    if bar is None:
        return FillMarkout(
            hours=hours,
            status="unavailable",
            observation_time=observation_time,
            observation_close=None,
            return_from_reference=None,
        )
    return FillMarkout(
        hours=hours,
        status="available",
        observation_time=observation_time,
        observation_close=bar.close,
        return_from_reference=(
            bar.close / fill.reference_price - Decimal("1")
        ),
    )


def decision_category(trace: DecisionTrace) -> str:
    """Classify only structured decision facts, never human-readable reasons."""
    if trace.data_veto:
        return "data_veto"
    if trace.valuation_veto:
        return "valuation_veto"
    if trace.risk_breaker:
        return "risk_breaker"
    if trace.correlation_veto:
        return "correlation_veto"
    if trace.portfolio_cap_applied:
        return "portfolio_cap"
    return f"{trace.market_state}:{trace.action}"


def build_holding_episodes(
    *,
    replay_label: str,
    scenario: str,
    fills: Sequence[SimulatedFill],
    traces: Sequence[DecisionTrace],
    bars_by_symbol: Mapping[str, Sequence[KlineData]],
    replay_end: datetime,
) -> tuple[EpisodeEvidence, ...]:
    """Segment every advisor fill into one valid per-symbol holding episode."""
    relevant_traces = tuple(
        item
        for item in traces
        if item.replay_label == replay_label and item.scenario == scenario
    )
    trace_index: dict[tuple[str, str], DecisionTrace] = {}
    for trace in relevant_traces:
        key = (trace.advice_run_id, trace.symbol)
        if key in trace_index:
            raise DiagnosticEventError("DIAGNOSTIC_INVALID_EVENT_CHAIN")
        trace_index[key] = trace

    grouped: dict[str, list[SimulatedFill]] = {}
    identities: set[tuple[str, str, str, datetime]] = set()
    for fill in sorted(
        fills,
        key=lambda item: (
            item.symbol,
            item.eligible_fill_time,
            item.side,
            item.advice_run_id,
        ),
    ):
        identity = (
            fill.advice_run_id,
            fill.symbol,
            fill.side,
            fill.eligible_fill_time,
        )
        if identity in identities or (
            fill.advice_run_id,
            fill.symbol,
        ) not in trace_index:
            raise DiagnosticEventError("DIAGNOSTIC_INVALID_EVENT_CHAIN")
        identities.add(identity)
        grouped.setdefault(fill.symbol, []).append(fill)

    episodes: list[EpisodeEvidence] = []
    for symbol, symbol_fills in sorted(grouped.items()):
        quantity = Decimal("0")
        current: list[SimulatedFill] = []
        for fill in symbol_fills:
            if fill.quantity <= 0:
                raise DiagnosticEventError("DIAGNOSTIC_INVALID_EVENT_CHAIN")
            if fill.side == "buy":
                if quantity == 0:
                    current = []
                quantity += fill.quantity
                current.append(fill)
            else:
                if quantity <= 0 or fill.quantity > quantity or not current:
                    raise DiagnosticEventError(
                        "DIAGNOSTIC_INVALID_EVENT_CHAIN"
                    )
                quantity -= fill.quantity
                current.append(fill)
                if quantity == 0:
                    episodes.append(
                        _episode_evidence(
                            replay_label=replay_label,
                            scenario=scenario,
                            symbol=symbol,
                            fills=tuple(current),
                            traces=relevant_traces,
                            bars=bars_by_symbol.get(symbol, ()),
                            replay_end=replay_end,
                            closed=True,
                        )
                    )
                    current = []
                    _enforce_episode_limit(episodes)
        if quantity > 0:
            episodes.append(
                _episode_evidence(
                    replay_label=replay_label,
                    scenario=scenario,
                    symbol=symbol,
                    fills=tuple(current),
                    traces=relevant_traces,
                    bars=bars_by_symbol.get(symbol, ()),
                    replay_end=replay_end,
                    closed=False,
                )
            )
            _enforce_episode_limit(episodes)
    return tuple(episodes)


def _episode_evidence(
    *,
    replay_label: str,
    scenario: str,
    symbol: str,
    fills: tuple[SimulatedFill, ...],
    traces: Sequence[DecisionTrace],
    bars: Sequence[KlineData],
    replay_end: datetime,
    closed: bool,
) -> EpisodeEvidence:
    start = fills[0].eligible_fill_time
    end = fills[-1].eligible_fill_time if closed else replay_end
    ordered_bars = tuple(
        sorted(
            (
                bar
                for bar in bars
                if bar.symbol == symbol
                and bar.interval == "1h"
                and start <= bar.timestamp
                and (
                    bar.timestamp <= end
                    if closed
                    else bar.timestamp < end
                )
            ),
            key=lambda item: item.timestamp,
        )
    )
    fills_by_time: dict[datetime, list[SimulatedFill]] = {}
    for fill in fills:
        fills_by_time.setdefault(fill.eligible_fill_time, []).append(fill)
    if any(
        instant not in {bar.timestamp for bar in ordered_bars}
        for instant in fills_by_time
    ):
        raise DiagnosticEventError("DIAGNOSTIC_INVALID_EVENT_CHAIN")

    quantity = Decimal("0")
    reference_buys = Decimal("0")
    reference_sells = Decimal("0")
    actual_buys = Decimal("0")
    actual_sells = Decimal("0")
    marked_path: list[Decimal] = []
    for bar in ordered_bars:
        for fill in fills_by_time.get(bar.timestamp, ()):
            if fill.side == "buy":
                quantity += fill.quantity
                reference_buys += fill.quantity * fill.reference_price
                actual_buys += fill.executed_notional + fill.fee
            else:
                if fill.quantity > quantity:
                    raise DiagnosticEventError(
                        "DIAGNOSTIC_INVALID_EVENT_CHAIN"
                    )
                quantity -= fill.quantity
                reference_sells += fill.quantity * fill.reference_price
                actual_sells += fill.executed_notional - fill.fee
        marked_path.append(
            actual_sells + quantity * bar.close - actual_buys
        )
    if not ordered_bars or (closed and quantity != 0):
        raise DiagnosticEventError("DIAGNOSTIC_INVALID_EVENT_CHAIN")

    mark_price = None if closed else ordered_bars[-1].close
    gross_pnl = (
        reference_sells + quantity * (mark_price or Decimal("0"))
        - reference_buys
    )
    net_pnl = (
        actual_sells + quantity * (mark_price or Decimal("0"))
        - actual_buys
    )
    favorable = max(marked_path)
    adverse = min(marked_path)
    episode_traces = tuple(
        trace
        for trace in traces
        if trace.symbol == symbol
        and fills[0].decision_time <= trace.decision_time
        and (
            trace.decision_time <= fills[-1].decision_time
            if closed
            else trace.decision_time < replay_end
        )
    )
    if not episode_traces:
        raise DiagnosticEventError("DIAGNOSTIC_INVALID_EVENT_CHAIN")
    state_counts = Counter(trace.market_state for trace in episode_traces)
    category_counts = Counter(
        decision_category(trace) for trace in episode_traces
    )
    sample_count = Decimal(len(episode_traces))
    allocations = tuple(
        trace.approved_target for trace in episode_traces
    )
    diagnostic_fills = tuple(
        DiagnosticFill(
            fill=fill,
            markouts=tuple(
                fill_markout(fill, bars, hours=hours)
                for hours in MARKOUT_HOURS
            ),
        )
        for fill in fills
    )
    entry_count, add_count, reduce_count, exit_count = _fill_counts(fills)
    return EpisodeEvidence(
        replay_label=replay_label,
        scenario=scenario,
        symbol=symbol,
        start=start,
        end=end,
        duration_hours=Decimal(
            str((end - start).total_seconds() / 3600)
        ),
        closed=closed,
        fills=diagnostic_fills,
        fill_count=len(fills),
        entry_count=entry_count,
        add_count=add_count,
        reduce_count=reduce_count,
        exit_count=exit_count,
        gross_pnl=gross_pnl,
        net_pnl=net_pnl,
        total_fee=sum((fill.fee for fill in fills), Decimal("0")),
        total_slippage=sum(
            (fill.slippage_cost for fill in fills),
            Decimal("0"),
        ),
        gross_buy_notional=reference_buys,
        favorable_excursion=favorable,
        adverse_excursion=adverse,
        favorable_excursion_ratio=(
            favorable / reference_buys if reference_buys > 0 else None
        ),
        adverse_excursion_ratio=(
            adverse / reference_buys if reference_buys > 0 else None
        ),
        max_allocation=max(allocations),
        average_allocation=sum(allocations, Decimal("0")) / sample_count,
        state_time_shares={
            state: Decimal(count) / sample_count
            for state, count in sorted(state_counts.items())
        },
        decision_category_counts=dict(sorted(category_counts.items())),
        mark_price=mark_price,
    )


def _fill_counts(
    fills: Sequence[SimulatedFill],
) -> tuple[int, int, int, int]:
    quantity = Decimal("0")
    entry = add = reduce = exit_count = 0
    for fill in fills:
        if fill.side == "buy":
            if quantity == 0:
                entry += 1
            else:
                add += 1
            quantity += fill.quantity
        else:
            quantity -= fill.quantity
            if quantity == 0:
                exit_count += 1
            else:
                reduce += 1
    return entry, add, reduce, exit_count


def _enforce_episode_limit(episodes: Sequence[EpisodeEvidence]) -> None:
    if len(episodes) > MAX_DIAGNOSTIC_EPISODES:
        raise DiagnosticEventError("DIAGNOSTIC_EVENT_LIMIT_EXCEEDED")

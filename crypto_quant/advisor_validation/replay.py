"""Deterministic, causal historical replay of the frozen advisor rules."""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_right
from dataclasses import asdict, dataclass, fields, is_dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, Literal, Mapping, Sequence, cast
from zoneinfo import ZoneInfo

from crypto_quant.advisor.config import AgentConfig
from crypto_quant.advisor.data_quality import MarketDataValidator, MarketSeries, QualityStatus
from crypto_quant.advisor.decision_core import AdvisorDecisionCore, DecisionPortfolioState
from crypto_quant.advisor.market_state import (
    MarketState,
    MarketStateEngine,
    MarketStateResult,
    MultiSymbolState,
)
from crypto_quant.advisor.risk_policy import return_correlation
from crypto_quant.advisor_validation.aggregation import (
    HistoricalView,
    WindowEligibility,
    aggregate_completed,
    calendar_half_years,
    decision_times,
)
from crypto_quant.advisor_validation.analytics import (
    GateInputs,
    PerformanceMetrics,
    StateAttribution,
    VerdictResult,
    compute_metrics,
    compute_state_attribution,
    evaluate_gates,
)
from crypto_quant.advisor_validation.benchmarks import (
    buy_and_hold_decision,
    dca_decisions,
    risk_matched_quarterly_decisions,
)
from crypto_quant.advisor_validation.contracts import (
    COST_SCENARIOS,
    RULE_VERSION,
    STRATEGY_SYMBOLS,
    CostScenario,
    GateResult,
    ValidationVerdict,
    assert_frozen_config,
    normalized_config_hash,
)
from crypto_quant.advisor_validation.diagnostic_trace import (
    DecisionTrace,
    ReplayTraceCollector,
)
from crypto_quant.advisor_validation.errors import DataFailureCode, ValidationError
from crypto_quant.advisor_validation.history_data import DatasetStore, HistoricalDataset
from crypto_quant.advisor_validation.simulation import (
    AllocationDecision,
    AuditCounters,
    NavPoint,
    ResearchPortfolio,
    SimulatedFill,
)
from crypto_quant.data.models import KlineData


_SHANGHAI = ZoneInfo("Asia/Shanghai")
_ONE_HOUR = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class ScenarioReplayResult:
    """One independently simulated strategy or benchmark path."""

    run_id: str
    scenario: str
    advice_count: int
    metrics: PerformanceMetrics
    attribution: Mapping[str, Mapping[str, StateAttribution]]
    audit: AuditCounters
    fills: tuple[SimulatedFill, ...]
    daily_nav: tuple[NavPoint, ...]


@dataclass(frozen=True, slots=True)
class WindowReplayResult:
    """Eligibility and optional independent base-cost half-year result."""

    label: str
    start: datetime
    end: datetime
    eligible: bool
    reason_code: str
    replay: ScenarioReplayResult | None


@dataclass(frozen=True, slots=True)
class ValidationReplayResult:
    """Complete deterministic result used by reports and verdict gates."""

    schema_version: str
    validation_run_id: str
    dataset_id: str
    rule_version: str
    config_hash: str
    scenarios: Mapping[str, CostScenario]
    continuous: Mapping[str, ScenarioReplayResult]
    benchmarks: Mapping[str, Mapping[str, ScenarioReplayResult]]
    windows: tuple[WindowReplayResult, ...]
    gates: tuple[GateResult, ...]
    verdict: ValidationVerdict
    integrity_failures: tuple[str, ...]
    maintenance_exclusions: tuple[str, ...] = ()

    def to_canonical_json(self) -> str:
        """Return a byte-stable normalized JSON representation."""
        return json.dumps(
            _json_value(self),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )


class _CausalSeries:
    """Pre-aggregated series indexed by close time for bounded replay reads."""

    def __init__(
        self,
        bars_by_symbol: Mapping[str, Sequence[KlineData]],
        *,
        cutoff: datetime,
    ) -> None:
        self.cutoff = cutoff
        self._series: dict[tuple[str, str], tuple[KlineData, ...]] = {}
        self._close_times: dict[tuple[str, str], tuple[datetime, ...]] = {}
        for symbol, rows in bars_by_symbol.items():
            one_hour = tuple(sorted(rows, key=lambda row: row.timestamp))
            self._add(symbol, "1h", one_hour, _ONE_HOUR)
            for interval, duration in (("4h", timedelta(hours=4)), ("1d", timedelta(days=1))):
                aggregate_interval = cast(Literal["4h", "1d"], interval)
                aggregated = aggregate_completed(
                    one_hour,
                    interval=aggregate_interval,
                    visible_through=cutoff,
                )
                self._add(symbol, interval, aggregated, duration)

    def _add(
        self,
        symbol: str,
        interval: str,
        rows: tuple[KlineData, ...],
        duration: timedelta,
    ) -> None:
        key = (symbol, interval)
        self._series[key] = rows
        self._close_times[key] = tuple(row.timestamp + duration for row in rows)

    def completed(
        self,
        symbol: str,
        interval: str,
        decision_at: datetime,
        *,
        limit: int,
    ) -> tuple[KlineData, ...]:
        if decision_at > self.cutoff:
            raise ValidationError(DataFailureCode.FUTURE_ACCESS, {"symbol": symbol})
        key = (symbol, interval)
        end = bisect_right(self._close_times[key], decision_at)
        return self._series[key][max(0, end - limit) : end]


class ValidationReplay:
    """Run frozen advisor rules against an immutable public-history dataset."""

    def __init__(
        self,
        config: AgentConfig,
        dataset: HistoricalDataset,
        *,
        trace_collector: ReplayTraceCollector | None = None,
    ) -> None:
        self.config = config
        self.dataset = dataset
        self.config_hash = normalized_config_hash(config)
        self.trace_collector = trace_collector

    def run(self) -> ValidationReplayResult:
        """Run all scenarios, benchmarks, windows, gates, and integrity checks."""
        try:
            assert_frozen_config(self.config)
            verified = DatasetStore(self.dataset.root.parent).resolve(
                self.dataset.manifest.dataset_id
            )
            return self._run_verified(verified)
        except ValidationError as exc:
            return self._invalid_result(exc.code.value)

    def _run_verified(self, dataset: HistoricalDataset) -> ValidationReplayResult:
        bars_by_symbol = {symbol: dataset.load_bars(symbol) for symbol in STRATEGY_SYMBOLS}
        manifest = dataset.manifest
        causal = _CausalSeries(bars_by_symbol, cutoff=manifest.cutoff)
        fills = HistoricalView(bars_by_symbol, visible_through=manifest.cutoff)
        scheduled = decision_times(manifest.scored_start, manifest.cutoff)

        continuous: dict[str, ScenarioReplayResult] = {}
        eligible_decisions: tuple[datetime, ...] = ()
        for scenario in COST_SCENARIOS:
            result, used = self._run_advisor(
                causal,
                fills,
                scheduled,
                scenario,
                label="continuous",
            )
            continuous[scenario.name] = result
            if not eligible_decisions:
                eligible_decisions = used

        benchmarks = {
            scenario.name: self._run_benchmarks(
                causal,
                fills,
                eligible_decisions,
                scenario,
            )
            for scenario in COST_SCENARIOS
        }

        window_results: list[WindowReplayResult] = []
        for window in calendar_half_years(manifest.scored_start, manifest.cutoff):
            replay: ScenarioReplayResult | None = None
            effective_window = window
            if window.eligible:
                window_decisions = tuple(
                    instant for instant in scheduled if window.start <= instant < window.end
                )
                if not window_decisions or not self._all_series_good(
                    causal,
                    window_decisions[0],
                ):
                    effective_window = replace(
                        window,
                        eligible=False,
                        reason_code="maintenance_warmup",
                    )
                else:
                    replay, _ = self._run_advisor(
                        causal,
                        fills,
                        window_decisions,
                        COST_SCENARIOS[0],
                        label=window.label,
                    )
            window_results.append(self._window_result(effective_window, replay))

        eligible_windows = tuple(
            item for item in window_results if item.eligible and item.replay is not None
        )
        positive_count = sum(
            item.replay.metrics.total_return > 0
            for item in eligible_windows
            if item.replay is not None
        )
        positive_ratio = (
            Decimal(positive_count) / Decimal(len(eligible_windows)) if eligible_windows else None
        )
        base = continuous["base"]
        verdict = evaluate_gates(
            GateInputs(
                base_max_drawdown=base.metrics.max_drawdown,
                stress_total_return=continuous["stress"].metrics.total_return,
                strategy_sharpe=base.metrics.sharpe,
                benchmark_sharpe=benchmarks["base"]["risk_matched"].metrics.sharpe,
                positive_window_ratio=positive_ratio,
                unsafe_risk_increase_count=base.audit.unsafe_risk_increase_count,
                eligible_window_count=len(eligible_windows),
            )
        )
        run_id = self._run_id("all", "complete")
        return ValidationReplayResult(
            schema_version="advisor-validation-replay-v1",
            validation_run_id=run_id,
            dataset_id=manifest.dataset_id,
            rule_version=RULE_VERSION,
            config_hash=self.config_hash,
            scenarios={scenario.name: scenario for scenario in COST_SCENARIOS},
            continuous=continuous,
            benchmarks=benchmarks,
            windows=tuple(window_results),
            gates=verdict.gates,
            verdict=verdict.verdict,
            integrity_failures=verdict.integrity_failures,
            maintenance_exclusions=tuple(
                instant.isoformat()
                for instant in manifest.maintenance_exclusions
            ),
        )

    def _run_advisor(
        self,
        causal: _CausalSeries,
        fill_view: HistoricalView,
        scheduled: Sequence[datetime],
        scenario: CostScenario,
        *,
        label: str,
    ) -> tuple[ScenarioReplayResult, tuple[datetime, ...]]:
        portfolio = ResearchPortfolio.initial()
        core = AdvisorDecisionCore(self.config)
        engine = MarketStateEngine(**asdict(self.config.market_state))
        validator = MarketDataValidator(self.config.data_quality)
        used: list[datetime] = []

        for instant in scheduled:
            batch = self._validated_batch(causal, validator, instant)
            all_good = all(
                series.status is QualityStatus.GOOD
                for intervals in batch.values()
                for series in intervals.values()
            )
            if not all_good:
                if used and not self.dataset.manifest.maintenance_exclusions:
                    raise ValidationError(DataFailureCode.MISSING_BAR)
                continue
            used.append(instant)
            correlation = return_correlation(
                list(batch["BTC/USDT"]["1d"].bars),
                list(batch["ETH/USDT"]["1d"].bars),
            )
            market_states = self._market_states(batch, engine, instant, correlation)
            prices = {symbol: batch[symbol]["1h"].bars[-1].close for symbol in STRATEGY_SYMBOLS}
            mark = portfolio.mark(
                instant,
                prices,
                market_states={
                    symbol: state.state.value for symbol, state in market_states.states.items()
                },
                daily_sample=instant.astimezone(_SHANGHAI).hour == 8,
            )
            snapshot = portfolio.risk_snapshot
            decision_result = core.generate_with_diagnostics(
                market_states=market_states,
                batch=batch,
                portfolio=DecisionPortfolioState(
                    current_positions=mark.allocations,
                    crypto_ratio=sum(mark.allocations.values(), Decimal("0")),
                    valuation_only_ratio=Decimal("0"),
                    daily_drawdown_pct=snapshot.daily_drawdown_pct,
                    max_drawdown_pct=snapshot.max_drawdown_pct,
                    valuation_available=True,
                    held_symbols=frozenset(
                        symbol
                        for symbol, quantity in portfolio.state.quantities.items()
                        if quantity > 0
                    ),
                ),
                correlation=correlation,
                now=instant,
                recent_pnls=portfolio.recent_realized_pnls(
                    instant,
                    hours=self.config.signal_fusion.cooldown_after_loss_bars,
                ),
            )
            advice = decision_result.advice
            advice_run_id = self._advice_id(scenario.name, label, instant)
            if self.trace_collector is not None:
                for symbol, diagnostic in decision_result.symbols.items():
                    self.trace_collector.record(
                        DecisionTrace(
                            replay_label=label,
                            scenario=scenario.name,
                            advice_run_id=advice_run_id,
                            decision_time=instant,
                            symbol=symbol,
                            market_state=diagnostic.market_state,
                            action=diagnostic.action.value,
                            allocation_before=diagnostic.allocation_before,
                            candidate_target=diagnostic.candidate_target,
                            risk_target=diagnostic.risk_target,
                            approved_target=diagnostic.approved_target,
                            data_veto=diagnostic.data_veto,
                            valuation_veto=diagnostic.valuation_veto,
                            risk_breaker=diagnostic.risk_breaker,
                            correlation_veto=diagnostic.correlation_veto,
                            portfolio_cap_applied=(
                                diagnostic.portfolio_cap_applied
                            ),
                            reason=diagnostic.reason,
                        )
                    )
            decision = AllocationDecision(
                advice_run_id=advice_run_id,
                decision_time=instant,
                targets={
                    symbol: item.target_position_pct
                    for symbol, item in advice.symbol_advices.items()
                },
                reason_codes={
                    symbol: item.reason for symbol, item in advice.symbol_advices.items()
                },
                risk_increase_allowed=True,
            )
            # Advice is fully materialized before the delayed fill bar is read.
            fill_bars = {
                symbol: bar
                for symbol in STRATEGY_SYMBOLS
                if (bar := fill_view.eligible_fill_bar(symbol, instant)) is not None
            }
            portfolio.rebalance(
                decision=decision,
                fill_bars=fill_bars,
                scenario=scenario,
            )

        return self._scenario_result(portfolio, scenario, label), tuple(used)

    def _validated_batch(
        self,
        causal: _CausalSeries,
        validator: MarketDataValidator,
        instant: datetime,
    ) -> dict[str, dict[str, MarketSeries]]:
        batch: dict[str, dict[str, MarketSeries]] = {}
        for symbol in STRATEGY_SYMBOLS:
            intervals: dict[str, MarketSeries] = {}
            for interval in ("1h", "4h", "1d"):
                required = self.config.data_quality.required_bars[interval]
                rows = causal.completed(
                    symbol,
                    interval,
                    instant,
                    limit=max(required, 40),
                )
                intervals[interval] = validator.validate(
                    symbol,
                    interval,
                    list(rows),
                    now=instant,
                )
            batch[symbol] = intervals
        return batch

    def _market_states(
        self,
        batch: Mapping[str, Mapping[str, MarketSeries]],
        engine: MarketStateEngine,
        instant: datetime,
        correlation: Decimal | None,
    ) -> MultiSymbolState:
        states: dict[str, MarketStateResult] = {}
        for symbol, intervals in batch.items():
            states[symbol] = engine.analyze(
                symbol,
                list(intervals["1h"].bars),
                list(intervals["4h"].bars),
                list(intervals["1d"].bars),
            )
        usable = [
            state for state in states.values() if state.state is not MarketState.INSUFFICIENT_DATA
        ]
        bullish = sum(state.state is MarketState.UPTREND for state in usable)
        bearish = sum(state.state is MarketState.DOWNTREND for state in usable)
        if not usable:
            sentiment = "neutral"
        elif bullish / len(usable) >= 0.6:
            sentiment = "bullish"
        elif bearish / len(usable) >= 0.6:
            sentiment = "bearish"
        elif bullish and bearish:
            sentiment = "mixed"
        else:
            sentiment = "neutral"
        high_volatility = sum(
            state.state is MarketState.HIGH_VOLATILITY for state in states.values()
        )
        if states and high_volatility >= len(states) / 2:
            risk_level = "extreme"
        elif high_volatility:
            risk_level = "high"
        elif sentiment == "mixed":
            risk_level = "moderate"
        else:
            risk_level = "low"
        return MultiSymbolState(
            states=states,
            overall_sentiment=sentiment,
            risk_level=risk_level,
            correlation_warning=(
                correlation is not None and correlation > self.config.risk.max_return_correlation
            ),
            timestamp=instant,
        )

    def _run_benchmarks(
        self,
        causal: _CausalSeries,
        fill_view: HistoricalView,
        eligible: Sequence[datetime],
        scenario: CostScenario,
    ) -> dict[str, ScenarioReplayResult]:
        if not eligible:
            raise ValidationError(DataFailureCode.MISSING_BAR)
        first = eligible[0]
        schedules: dict[str, tuple[AllocationDecision, ...]] = {
            "raw_btc": (buy_and_hold_decision("btc_hold", first),),
            "raw_eth": (buy_and_hold_decision("eth_hold", first),),
            "raw_50_50": (buy_and_hold_decision("balanced_hold", first),),
            "dca": dca_decisions(eligible, tranche_count=12),
            "risk_matched": risk_matched_quarterly_decisions(eligible),
        }
        return {
            name: self._run_benchmark_path(
                causal,
                fill_view,
                eligible,
                scenario,
                name,
                schedule,
            )
            for name, schedule in schedules.items()
        }

    def _run_benchmark_path(
        self,
        causal: _CausalSeries,
        fill_view: HistoricalView,
        eligible: Sequence[datetime],
        scenario: CostScenario,
        name: str,
        schedule: Sequence[AllocationDecision],
    ) -> ScenarioReplayResult:
        portfolio = ResearchPortfolio.initial()
        by_time = {decision.decision_time: decision for decision in schedule}
        for instant in eligible:
            prices = {
                symbol: causal.completed(symbol, "1h", instant, limit=1)[-1].close
                for symbol in STRATEGY_SYMBOLS
            }
            portfolio.mark(
                instant,
                prices,
                daily_sample=instant.astimezone(_SHANGHAI).hour == 8,
            )
            decision = by_time.get(instant)
            if decision is None:
                continue
            fill_bars = {
                symbol: bar
                for symbol in STRATEGY_SYMBOLS
                if (bar := fill_view.eligible_fill_bar(symbol, instant)) is not None
            }
            portfolio.rebalance(
                decision=replace(
                    decision,
                    advice_run_id=self._advice_id(scenario.name, name, instant),
                ),
                fill_bars=fill_bars,
                scenario=scenario,
            )
        return self._scenario_result(portfolio, scenario, f"benchmark-{name}")

    def _scenario_result(
        self,
        portfolio: ResearchPortfolio,
        scenario: CostScenario,
        label: str,
    ) -> ScenarioReplayResult:
        nav = portfolio.daily_nav_points
        if len(nav) < 2:
            raise ValidationError(DataFailureCode.MISSING_BAR)
        return ScenarioReplayResult(
            run_id=self._run_id(scenario.name, label),
            scenario=scenario.name,
            advice_count=portfolio.audit.advice_count,
            metrics=compute_metrics(nav, portfolio.fills),
            attribution=compute_state_attribution(nav),
            audit=portfolio.audit,
            fills=portfolio.fills,
            daily_nav=nav,
        )

    def _all_series_good(self, causal: _CausalSeries, instant: datetime) -> bool:
        validator = MarketDataValidator(self.config.data_quality)
        return all(
            series.status is QualityStatus.GOOD
            for intervals in self._validated_batch(causal, validator, instant).values()
            for series in intervals.values()
        )

    @staticmethod
    def _window_result(
        window: WindowEligibility,
        replay: ScenarioReplayResult | None,
    ) -> WindowReplayResult:
        return WindowReplayResult(
            label=window.label,
            start=window.start,
            end=window.end,
            eligible=window.eligible,
            reason_code=window.reason_code,
            replay=replay,
        )

    def _advice_id(self, scenario: str, label: str, instant: datetime) -> str:
        return self._digest("advice", scenario, label, instant.isoformat())

    def _run_id(self, scenario: str, label: str) -> str:
        return self._digest("run", scenario, label)

    def _digest(self, *parts: str) -> str:
        payload = "|".join(
            (
                self.dataset.manifest.dataset_id,
                RULE_VERSION,
                self.config_hash,
                *parts,
            )
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _invalid_result(self, failure: str) -> ValidationReplayResult:
        verdict: VerdictResult = evaluate_gates(
            GateInputs(
                base_max_drawdown=Decimal("0"),
                stress_total_return=Decimal("0"),
                strategy_sharpe=None,
                benchmark_sharpe=None,
                positive_window_ratio=None,
                unsafe_risk_increase_count=0,
                eligible_window_count=0,
                integrity_failures=(failure,),
            )
        )
        return ValidationReplayResult(
            schema_version="advisor-validation-replay-v1",
            validation_run_id=self._run_id("invalid", failure),
            dataset_id=self.dataset.manifest.dataset_id,
            rule_version=RULE_VERSION,
            config_hash=self.config_hash,
            scenarios={scenario.name: scenario for scenario in COST_SCENARIOS},
            continuous={},
            benchmarks={},
            windows=(),
            gates=verdict.gates,
            verdict=verdict.verdict,
            integrity_failures=verdict.integrity_failures,
        )


def _json_value(value: Any) -> Any:
    if is_dataclass(value):
        return {field.name: _json_value(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in sorted(value.items())}
    if isinstance(value, (tuple, list, frozenset)):
        return [_json_value(item) for item in value]
    return value

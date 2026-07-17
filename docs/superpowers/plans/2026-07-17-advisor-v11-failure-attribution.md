# Advisor v1.1 Failure Attribution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a deterministic, read-only event-attribution subsystem that explains the frozen `advisor-v1.1` Sharpe and half-year consistency failures without changing strategy behavior or recommending parameters.

**Architecture:** Add a structured diagnostics result alongside the existing pure decision core, collect optional replay traces without changing canonical replay output, and transform frozen fills plus public bars into symbol holding episodes. A separate diagnostic runner verifies exact parity with the pinned validation report before producing compact JSON/Markdown evidence under validation-only state.

**Tech Stack:** Python 3.13, frozen dataclasses, `Decimal`, pytest, Ruff, mypy, argparse, canonical JSON, SHA-256, existing immutable Binance validation datasets.

## Global Constraints

- Work only on `/private/tmp/BIBI-codex-alt-risk` and branch `codex/alt-risk-portfolio`.
- Use one Agent only and follow TDD: failing test, observed RED, minimal implementation, focused GREEN, then regression.
- Keep `advisor-v1.1`, its config hash, six gates, formal dataset, and validation report immutable.
- Task 11 changes diagnostics only; do not change targets, signals, market states, risk policy outcomes, fill semantics, costs, or benchmarks.
- Do not search, fit, rank, or recommend parameter values.
- Future `advisor-v1.2` may change at most two mechanisms, but v1.2 is outside this plan.
- Do not merge `main`, load launchd, configure SendKey, initialize real holdings, access private exchange APIs, or create orders.
- Do not read or write live portfolio, NAV, alert, notification, or advisor audit state.
- Post-event prices are `hindsight_only` and must never reach advice, risk, allocation, or fill code.
- Use exact 24h, 72h, and 168h candle-close markouts; missing exact candles are unavailable and never interpolated.
- `MAX_DIAGNOSTIC_EPISODES = 10_000`; exceeding it is `INVALID_DATA`, never truncation.
- Continue using the existing 60 verified Binance maintenance exclusions without synthesis.
- Update the existing Draft PR only after the full Task 11 verification passes; never mark it ready or merge it.

---

### Task 1: Expose Structured Decision Diagnostics Without Behavior Change

**Files:**
- Create: `crypto_quant/advisor/decision_diagnostics.py`
- Modify: `crypto_quant/advisor/decision_core.py`
- Test: `tests/test_advisor_decision_core.py`

**Interfaces:**
- Consumes: `PortfolioAdvice`, `TradingAdvice`, `MarketStateResult`, and existing `DecisionPortfolioState`.
- Produces: `SymbolDecisionDiagnostics`, `AdvisorDecisionResult`, and `AdvisorDecisionCore.generate_with_diagnostics(...)`.

- [ ] **Step 1: Write failing diagnostics parity tests**

Add these imports and tests to `tests/test_advisor_decision_core.py` using the file's existing `_batch()`, `_market_states()`, `_portfolio_state()`, and `NOW` fixtures:

```python
from crypto_quant.advisor.decision_diagnostics import AdvisorDecisionResult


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

    assert all(isinstance(item.correlation_veto, bool) for item in result.symbols.values())
    assert all(isinstance(item.risk_breaker, bool) for item in result.symbols.values())
    assert all(isinstance(item.portfolio_cap_applied, bool) for item in result.symbols.values())
```

- [ ] **Step 2: Run the focused tests and observe RED**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_decision_core.py::test_generate_with_diagnostics_preserves_exact_advice \
  tests/test_advisor_decision_core.py::test_decision_diagnostics_are_structured_not_reason_parsing \
  -q
```

Expected: collection fails because `decision_diagnostics` and
`generate_with_diagnostics` do not exist.

- [ ] **Step 3: Add immutable diagnostics contracts**

Create `crypto_quant/advisor/decision_diagnostics.py`:

```python
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping

from crypto_quant.advisor.signal_fusion import AdviceAction, PortfolioAdvice


@dataclass(frozen=True, slots=True)
class SymbolDecisionDiagnostics:
    symbol: str
    market_state: str
    action: AdviceAction
    allocation_before: Decimal
    candidate_target: Decimal
    risk_target: Decimal
    approved_target: Decimal
    data_veto: bool
    valuation_veto: bool
    risk_breaker: bool
    correlation_veto: bool
    portfolio_cap_applied: bool
    reason: str


@dataclass(frozen=True, slots=True)
class AdvisorDecisionResult:
    advice: PortfolioAdvice
    symbols: Mapping[str, SymbolDecisionDiagnostics]
```

- [ ] **Step 4: Refactor the core through one implementation path**

In `crypto_quant/advisor/decision_core.py`, make `generate(...)` delegate:

```python
return self.generate_with_diagnostics(
    market_states=market_states,
    batch=batch,
    portfolio=portfolio,
    correlation=correlation,
    now=now,
    recent_pnls=recent_pnls,
).advice
```

Implement `generate_with_diagnostics(...)` with the same explicit signature as
`generate(...)`. Preserve the current operation order:

1. generate each signal-fusion candidate;
2. construct its `RiskContext`;
3. apply `RiskPolicy`;
4. clamp portfolio targets;
5. apply the existing unavailable-valuation hold behavior;
6. derive the unchanged overall action, cash suggestion, risk summary, warnings,
   and next-check time.

Retain the candidate, risk-adjusted, clamped, and final objects and construct:

```python
SymbolDecisionDiagnostics(
    symbol=symbol,
    market_state=market_states.states[symbol].state.value,
    action=final_item.action,
    allocation_before=portfolio.current_positions[symbol],
    candidate_target=candidate.target_position_pct,
    risk_target=risk_adjusted.target_position_pct,
    approved_target=final_item.target_position_pct,
    data_veto=context.data_status is not QualityStatus.GOOD,
    valuation_veto=not portfolio.valuation_available,
    risk_breaker=(
        context.daily_drawdown_pct >= self.config.risk.max_daily_drawdown_pct
        or context.max_drawdown_pct >= self.config.risk.max_total_drawdown_pct
    ),
    correlation_veto=(
        context.max_pair_correlation is not None
        and context.max_pair_correlation
        > self.config.risk.max_return_correlation
        and candidate.target_position_pct > context.current_position_pct
    ),
    portfolio_cap_applied=(
        clamped[symbol].target_position_pct
        != risk_adjusted.target_position_pct
    ),
    reason=final_item.reason,
)
```

Return `AdvisorDecisionResult(advice=advice, symbols=diagnostics)`. Do not
duplicate the original strategy logic in `generate`.

- [ ] **Step 5: Run parity and live/core regressions**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_decision_core.py \
  tests/test_advisor_orchestration.py \
  -q
```

Expected: all tests pass and existing live advice objects remain equal.

- [ ] **Step 6: Run static checks and commit**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m ruff check \
  crypto_quant/advisor/decision_diagnostics.py \
  crypto_quant/advisor/decision_core.py \
  tests/test_advisor_decision_core.py
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m mypy --follow-imports=skip \
  crypto_quant/advisor/decision_diagnostics.py \
  crypto_quant/advisor/decision_core.py
git diff --check
```

Expected: all commands exit zero.

Commit:

```bash
git add \
  crypto_quant/advisor/decision_diagnostics.py \
  crypto_quant/advisor/decision_core.py \
  tests/test_advisor_decision_core.py
git commit -m "refactor: expose structured advisor diagnostics"
```

---

### Task 2: Collect Optional Replay Traces With Canonical Parity

**Files:**
- Create: `crypto_quant/advisor_validation/diagnostic_trace.py`
- Modify: `crypto_quant/advisor_validation/replay.py`
- Test: `tests/test_advisor_validation_replay.py`
- Test: `tests/test_advisor_validation_causality.py`

**Interfaces:**
- Consumes: `AdvisorDecisionResult` from Task 1 and replay scenario/label context.
- Produces: `DecisionTrace`, `ReplayTraceCollector.records`, and optional `trace_collector` injection on `ValidationReplay`.

- [ ] **Step 1: Write failing trace and parity tests**

Add to `tests/test_advisor_validation_replay.py`:

```python
from crypto_quant.advisor_validation.diagnostic_trace import ReplayTraceCollector


def test_optional_trace_collection_does_not_change_canonical_replay(
    tmp_path: Path,
) -> None:
    dataset = _dataset(tmp_path)
    config = load_agent_config("config/agent.yaml")
    baseline = ValidationReplay(config, dataset).run()
    collector = ReplayTraceCollector()

    traced = ValidationReplay(
        config,
        dataset,
        trace_collector=collector,
    ).run()

    assert traced.to_canonical_json() == baseline.to_canonical_json()
    assert collector.records
    assert {item.symbol for item in collector.records} == {
        "BTC/USDT",
        "ETH/USDT",
    }
    assert all(item.reason for item in collector.records)
    assert all(item.replay_label for item in collector.records)
```

Add a causality test to `tests/test_advisor_validation_causality.py` that
modifies one candle strictly after a collected trace's decision time and asserts
all earlier trace records and advice IDs are unchanged.

- [ ] **Step 2: Run tests and observe RED**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_validation_replay.py::test_optional_trace_collection_does_not_change_canonical_replay \
  tests/test_advisor_validation_causality.py \
  -q
```

Expected: FAIL because the trace module and constructor argument do not exist.

- [ ] **Step 3: Add the trace contracts**

Create `crypto_quant/advisor_validation/diagnostic_trace.py`:

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class DecisionTrace:
    replay_label: str
    scenario: str
    advice_run_id: str
    decision_time: datetime
    symbol: str
    market_state: str
    action: str
    allocation_before: Decimal
    candidate_target: Decimal
    risk_target: Decimal
    approved_target: Decimal
    data_veto: bool
    valuation_veto: bool
    risk_breaker: bool
    correlation_veto: bool
    portfolio_cap_applied: bool
    reason: str


class ReplayTraceCollector:
    def __init__(self) -> None:
        self._records: list[DecisionTrace] = []

    @property
    def records(self) -> tuple[DecisionTrace, ...]:
        return tuple(self._records)

    def record(self, trace: DecisionTrace) -> None:
        self._records.append(trace)
```

- [ ] **Step 4: Wire traces into replay without changing replay contracts**

Extend `ValidationReplay.__init__`:

```python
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
```

In `_run_advisor`, compute `advice_run_id` before creating the decision, call
`core.generate_with_diagnostics(...)`, use `.advice` for the unchanged
allocation decision, and when a collector exists append one `DecisionTrace`
per symbol from `.symbols`. The collector must not be included in
`ValidationReplayResult` or its canonical JSON.

- [ ] **Step 5: Run replay, causality, and determinism tests**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_validation_replay.py \
  tests/test_advisor_validation_causality.py \
  -q
```

Expected: all tests pass, including canonical byte equality with and without
collection.

- [ ] **Step 6: Commit**

```bash
git add \
  crypto_quant/advisor_validation/diagnostic_trace.py \
  crypto_quant/advisor_validation/replay.py \
  tests/test_advisor_validation_replay.py \
  tests/test_advisor_validation_causality.py
git commit -m "feat: collect deterministic advisor replay traces"
```

---

### Task 3: Build Holding Episodes and Exact Markouts

**Files:**
- Create: `crypto_quant/advisor_validation/diagnostic_events.py`
- Create: `tests/test_advisor_validation_diagnostic_events.py`

**Interfaces:**
- Consumes: one advisor `ScenarioReplayResult`, matching `DecisionTrace` rows, symbol 1h bars, replay label, and replay end.
- Produces: `FillMarkout`, `EpisodeEvidence`, and `build_holding_episodes(...)`.

- [ ] **Step 1: Write failing closed/open episode tests**

Create `tests/test_advisor_validation_diagnostic_events.py` with deterministic
bars, traces, and `SimulatedFill` fixtures. Cover:

```python
def test_fills_form_one_closed_episode_with_exact_cost_reconciliation() -> None:
    episodes = build_holding_episodes(
        replay_label="2025-H1",
        scenario="base",
        fills=(buy_fill(), add_fill(), partial_sell_fill(), exit_fill()),
        traces=decision_traces(),
        bars_by_symbol={"BTC/USDT": hourly_bars()},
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
    assert episode.net_pnl == expected_net_cash_flow()
    assert episode.total_fee == sum(item.fill.fee for item in episode.fills)
    assert episode.total_slippage == sum(
        item.fill.slippage_cost for item in episode.fills
    )


def test_open_episode_is_marked_without_synthetic_exit() -> None:
    episode = build_holding_episodes(
        replay_label="continuous",
        scenario="base",
        fills=(buy_fill(),),
        traces=decision_traces(),
        bars_by_symbol={"BTC/USDT": hourly_bars()},
        replay_end=END,
    )[0]

    assert episode.closed is False
    assert episode.exit_count == 0
    assert episode.mark_price == hourly_bars()[-1].close
    assert all(item.fill.side in {"buy", "sell"} for item in episode.fills)
```

- [ ] **Step 2: Write failing markout and missing-hour tests**

Add:

```python
@pytest.mark.parametrize("hours", (24, 72, 168))
def test_markout_uses_candle_closing_exactly_at_horizon(hours: int) -> None:
    markout = fill_markout(buy_fill(), hourly_bars(), hours=hours)
    expected_bar = next(
        bar
        for bar in hourly_bars()
        if bar.timestamp
        == buy_fill().eligible_fill_time + timedelta(hours=hours - 1)
    )
    assert markout.observation_close == expected_bar.close
    assert markout.hindsight_only is True


def test_missing_exact_markout_candle_is_unavailable_without_substitution() -> None:
    bars = tuple(
        bar
        for bar in hourly_bars()
        if bar.timestamp != buy_fill().eligible_fill_time + timedelta(hours=23)
    )
    markout = fill_markout(buy_fill(), bars, hours=24)
    assert markout.status == "unavailable"
    assert markout.observation_close is None
```

- [ ] **Step 3: Run the new test file and observe RED**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_validation_diagnostic_events.py \
  -q
```

Expected: collection fails because `diagnostic_events` does not exist.

- [ ] **Step 4: Add complete immutable event contracts**

Create `crypto_quant/advisor_validation/diagnostic_events.py` with:

```python
MAX_DIAGNOSTIC_EPISODES = 10_000
MARKOUT_HOURS = (24, 72, 168)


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
```

Add a stable `DiagnosticEventError(code: str)` for invalid chains and episode
limit overflow.

- [ ] **Step 5: Implement exact segmentation and cash-flow math**

Implement:

```python
def fill_markout(
    fill: SimulatedFill,
    bars: Sequence[KlineData],
    *,
    hours: int,
) -> FillMarkout:
    if hours not in MARKOUT_HOURS:
        raise ValueError("unsupported markout horizon")
    observation_open = fill.eligible_fill_time + timedelta(hours=hours - 1)
    by_open = {bar.timestamp: bar for bar in bars}
    bar = by_open.get(observation_open)
    observation_time = fill.eligible_fill_time + timedelta(hours=hours)
    if bar is None:
        return FillMarkout(hours, "unavailable", observation_time, None, None)
    return FillMarkout(
        hours,
        "available",
        observation_time,
        bar.close,
        bar.close / fill.reference_price - Decimal("1"),
    )
```

Implement `build_holding_episodes(...)` by sorting fills by
`eligible_fill_time`, tracking exact quantity per symbol, starting an episode
at zero-to-positive, and closing it only when quantity becomes exactly zero.
Apply each fill before marking that hour's close.

At every hourly close, compute:

```python
gross_marked = (
    cumulative_reference_sell
    + quantity * close
    - cumulative_reference_buy
)
net_marked = (
    cumulative_actual_sell_after_fee
    + quantity * close
    - cumulative_actual_buy_with_fee
)
```

Use trace rows inside the episode for allocation and state/category aggregates.
Derive the category from structured fields:

```python
def decision_category(trace: DecisionTrace) -> str:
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
```

Do not inspect `trace.reason` to categorize.

- [ ] **Step 6: Add invalid-chain and event-limit tests**

Test sell-before-buy, negative reconstructed quantity, missing trace linkage,
duplicate fill identity, and 10,001 episodes. Assert stable codes:

```python
assert captured.value.code == "DIAGNOSTIC_INVALID_EVENT_CHAIN"
assert overflow.value.code == "DIAGNOSTIC_EVENT_LIMIT_EXCEEDED"
```

- [ ] **Step 7: Run focused checks and commit**

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_validation_diagnostic_events.py \
  -q
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m ruff check \
  crypto_quant/advisor_validation/diagnostic_events.py \
  tests/test_advisor_validation_diagnostic_events.py
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m mypy --follow-imports=skip \
  crypto_quant/advisor_validation/diagnostic_events.py
git diff --check
git add \
  crypto_quant/advisor_validation/diagnostic_events.py \
  tests/test_advisor_validation_diagnostic_events.py
git commit -m "feat: attribute advisor holding episodes"
```

Expected: all focused checks pass.

---

### Task 4: Verify Baseline Parity and Aggregate Failure Evidence

**Files:**
- Create: `crypto_quant/advisor_validation/diagnostic_analytics.py`
- Create: `tests/test_advisor_validation_diagnostic_analytics.py`
- Modify: `crypto_quant/advisor_validation/analytics.py` only if a public pure helper is needed; do not change existing metric results.

**Interfaces:**
- Consumes: pinned report payload, fresh `ValidationReplayResult`, episode evidence, and base risk-matched daily NAV.
- Produces: `BaselineParity`, `EvidenceFamilySummary`, `BenchmarkGapSummary`, `DiagnosticAnalysis`, and `analyze_diagnostics(...)`.

- [ ] **Step 1: Write failing exact baseline parity tests**

Create `tests/test_advisor_validation_diagnostic_analytics.py`:

```python
def test_baseline_parity_accepts_exact_pinned_contract() -> None:
    parity = verify_baseline_parity(
        report_payload=report_payload(),
        replay_result=replay_result(),
    )
    assert parity.matched is True
    assert parity.validation_run_id == "a" * 64


@pytest.mark.parametrize(
    "mutator",
    (
        lambda payload: payload["provenance"].update(dataset_id="b" * 64),
        lambda payload: payload.update(verdict="PASS"),
        lambda payload: payload["gates"][0].update(actual="0.99"),
        lambda payload: payload["results"]["continuous"]["base"][
            "metrics"
        ].update(sharpe="99"),
    ),
)
def test_baseline_parity_fails_closed_on_any_analytical_change(mutator) -> None:
    payload = report_payload()
    mutator(payload)
    with pytest.raises(DiagnosticAnalyticsError) as captured:
        verify_baseline_parity(payload, replay_result())
    assert captured.value.code == "DIAGNOSTIC_BASELINE_MISMATCH"
```

- [ ] **Step 2: Write failing aggregation and benchmark tests**

Add tests that assert:

- all 11 eligible half-year labels appear;
- positive and negative windows remain separate;
- entry timing contains weighted 24h/72h/168h markouts;
- cost drag reconciles fees plus slippage;
- daily advisor-minus-benchmark returns align only on exact timestamps;
- missing benchmark timestamps fail with
  `DIAGNOSTIC_BASELINE_MISMATCH`;
- no output key contains `parameter`, `optimal`, or `recommended_value`.

- [ ] **Step 3: Run the analytics tests and observe RED**

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_validation_diagnostic_analytics.py \
  -q
```

Expected: collection fails because the analytics module does not exist.

- [ ] **Step 4: Add analytics contracts and canonical baseline fingerprints**

Create contracts:

```python
@dataclass(frozen=True, slots=True)
class BaselineParity:
    validation_run_id: str
    dataset_id: str
    rule_version: str
    config_hash: str
    matched: bool
    analytical_hash: str


@dataclass(frozen=True, slots=True)
class DirectionalWindows:
    supporting_windows: tuple[str, ...]
    contradicting_windows: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EvidenceFamilySummary:
    name: str
    by_window: Mapping[str, Mapping[str, Decimal | int | None]]
    directional_windows: Mapping[str, DirectionalWindows]


@dataclass(frozen=True, slots=True)
class BenchmarkGapSummary:
    aligned_day_count: int
    cumulative_active_return: Decimal
    by_window: Mapping[str, Decimal]
    advisor_average_exposure: Decimal
    benchmark_average_exposure: Decimal


@dataclass(frozen=True, slots=True)
class DiagnosticAnalysis:
    parity: BaselineParity
    eligible_windows: tuple[str, ...]
    episode_count: int
    families: Mapping[str, EvidenceFamilySummary]
    benchmark_gap: BenchmarkGapSummary
```

Build canonical baseline dictionaries from both sources containing exactly:
provenance identifiers, verdict, integrity failures, all gates, continuous
metrics, benchmark metrics, window eligibility/reason/metrics, and maintenance
exclusions. Serialize with sorted compact JSON and compare SHA-256 hashes.

- [ ] **Step 5: Implement the six fixed evidence families**

Implement deterministic summaries named exactly:

```python
EVIDENCE_FAMILIES = (
    "entry_timing",
    "exit_timing",
    "churn_cost_drag",
    "sizing_path",
    "regime_exposure",
    "portfolio_interaction",
)
```

Use only factual signed metrics:

- `entry_timing`: notional-weighted buy markouts by fixed horizon and early
  adverse excursion;
- `exit_timing`: notional-weighted sell markouts, pre-exit adverse excursion,
  and closed episode net PnL;
- `churn_cost_drag`: fill count, allocation changes, turnover, fee, slippage,
  and cost-to-gross-buy-notional;
- `sizing_path`: allocation before/after adds and marked PnL following adds or
  reductions;
- `regime_exposure`: allocation time share and net PnL grouped by frozen state;
- `portfolio_interaction`: overlap exposure and structured veto/cap counts.

For every signed submetric, store separate `DirectionalWindows`:

- buy 72h markout: negative windows support adverse entry timing, non-negative
  windows contradict it;
- sell 72h markout: positive windows support premature-exit evidence,
  non-positive windows show protective or neutral exits;
- add 72h markout: negative windows support adverse sizing-after-entry,
  non-negative windows contradict it;
- state PnL: negative windows support adverse exposure for that exact state,
  non-negative windows contradict it;
- cost drag: positive-cost windows support the factual presence of drag and
  zero-cost windows contradict it; magnitude remains visible and is required
  before any mechanism is considered material;
- portfolio interaction: report veto, cap, overlap, and following active-return
  submetrics separately rather than collapsing them to one sign.

Store every raw signed statistic so labels are auditable. Do not combine
submetrics into a mechanism score or generate mechanism recommendations.

- [ ] **Step 6: Implement exact risk-matched active-return evidence**

Align daily NAV on identical timestamps and compute:

```python
advisor_return = later_advisor.nav / earlier_advisor.nav - Decimal("1")
benchmark_return = later_benchmark.nav / earlier_benchmark.nav - Decimal("1")
active_return = advisor_return - benchmark_return
```

For each window, compound each series independently:

```python
advisor_growth = Decimal("1")
benchmark_growth = Decimal("1")
for advisor_return, benchmark_return in aligned_returns:
    advisor_growth *= Decimal("1") + advisor_return
    benchmark_growth *= Decimal("1") + benchmark_return
window_active_return = advisor_growth - benchmark_growth
```

Aggregate the compounded return difference, drawdown difference, and average
gross exposure by eligible half-year. Fail closed if either series has a
missing aligned day.

- [ ] **Step 7: Run focused tests and commit**

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_validation_diagnostic_analytics.py \
  -q
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m ruff check \
  crypto_quant/advisor_validation/diagnostic_analytics.py \
  tests/test_advisor_validation_diagnostic_analytics.py
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m mypy --follow-imports=skip \
  crypto_quant/advisor_validation/diagnostic_analytics.py
git add \
  crypto_quant/advisor_validation/diagnostic_analytics.py \
  tests/test_advisor_validation_diagnostic_analytics.py
git commit -m "feat: aggregate advisor failure evidence"
```

Expected: all commands pass.

---

### Task 5: Write Compact Deterministic Diagnostic Reports

**Files:**
- Create: `crypto_quant/advisor_validation/diagnostic_report.py`
- Create: `tests/test_advisor_validation_diagnostic_report.py`

**Interfaces:**
- Consumes: `DiagnosticAnalysis`, complete episode evidence, and frozen provenance.
- Produces: `DiagnosticReportWriter.write(...)`, `.read(...)`, JSON/Markdown artifacts, and atomic latest index.

- [ ] **Step 1: Write failing report contract tests**

Create `tests/test_advisor_validation_diagnostic_report.py`:

```python
def test_diagnostic_report_is_deterministic_complete_and_parameter_free(
    tmp_path: Path,
) -> None:
    writer = DiagnosticReportWriter(tmp_path)
    first = writer.write(diagnostic_result())
    first_bytes = first.json_path.read_bytes()
    second = writer.write(diagnostic_result())

    assert second.json_path.read_bytes() == first_bytes
    payload = writer.read("latest")
    assert payload["schema_version"] == "advisor-diagnostic-report-v1"
    assert payload["baseline_parity"]["matched"] is True
    assert set(payload["evidence_families"]) == set(EVIDENCE_FAMILIES)
    assert payload["limitations"]["markouts"] == "hindsight_only"
    serialized = json.dumps(payload, sort_keys=True).lower()
    for forbidden in ("parameter_recommendations", "optimal_parameter", "buy now", "sell now"):
        assert forbidden not in serialized


def test_report_over_event_limit_fails_without_replacing_latest(
    tmp_path: Path,
) -> None:
    writer = DiagnosticReportWriter(tmp_path)
    original = writer.write(diagnostic_result())
    before = original.latest_path.read_bytes()
    with pytest.raises(DiagnosticReportError) as captured:
        writer.write(diagnostic_result(episode_count=10_001))
    assert captured.value.code == "DIAGNOSTIC_EVENT_LIMIT_EXCEEDED"
    assert original.latest_path.read_bytes() == before
```

- [ ] **Step 2: Run tests and observe RED**

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_validation_diagnostic_report.py \
  -q
```

Expected: collection fails because `diagnostic_report` does not exist.

- [ ] **Step 3: Implement report identity and atomic storage**

Create:

```python
DIAGNOSTIC_REPORT_SCHEMA = "advisor-diagnostic-report-v1"


@dataclass(frozen=True, slots=True)
class DiagnosticArtifacts:
    json_path: Path
    markdown_path: Path
    latest_path: Path


class DiagnosticReportError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

    def to_public_dict(self) -> dict[str, str]:
        return {"error_code": self.code}
```

Derive `diagnostic_id` from normalized schema, validation run ID, dataset ID,
rule version, config hash, parity analytical hash, fixed horizons, fixed
evidence-family names, and episode limit.

Write same-directory temporary files, `fsync`, and `os.replace`; replace
`latest.json` last. Preserve the prior latest index on any failure.

- [ ] **Step 4: Implement compact JSON and Markdown**

JSON contains full episode records but no hourly bar or full NAV arrays. Include
counts, parity, exclusions, all fixed evidence families, benchmark gap,
supporting/contradicting windows, stable limitations, and integrity failures.

Markdown includes:

- pinned run/dataset/rule provenance;
- baseline parity status;
- table of six evidence families;
- risk-matched active-return summary;
- supporting and contradicting window labels;
- explicit hindsight and no-parameter-recommendation limitations;
- no trading instruction language.

Assert serialized JSON is below 10 MiB; otherwise raise
`DIAGNOSTIC_SERIALIZATION_FAILED`.

- [ ] **Step 5: Add redacted error and corrupt-artifact tests**

Test invalid IDs, corrupt latest index, schema mismatch, serialization failure,
write failure, URL/query-token redaction, and no partial artifact publication.

- [ ] **Step 6: Run focused tests and commit**

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_validation_diagnostic_report.py \
  -q
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m ruff check \
  crypto_quant/advisor_validation/diagnostic_report.py \
  tests/test_advisor_validation_diagnostic_report.py
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m mypy --follow-imports=skip \
  crypto_quant/advisor_validation/diagnostic_report.py
git add \
  crypto_quant/advisor_validation/diagnostic_report.py \
  tests/test_advisor_validation_diagnostic_report.py
git commit -m "feat: report advisor failure evidence"
```

---

### Task 6: Add Isolated Diagnostic CLI Commands

**Files:**
- Create: `crypto_quant/advisor_validation/diagnostic_runner.py`
- Modify: `crypto_quant/advisor_validation/runner.py`
- Modify: `main_agent.py`
- Modify: `README.md`
- Test: `tests/test_advisor_cli.py`
- Test: `tests/test_advisor_validation_isolation.py`
- Create: `tests/test_advisor_validation_diagnostic_runner.py`

**Interfaces:**
- Consumes: existing validation report, its pinned dataset, config, trace collector, event builder, analytics, and report writer.
- Produces: `run_diagnostic(...)`, CLI `validate diagnose --run <ref>`, and CLI `validate diagnose-show <ref>`.

- [ ] **Step 1: Write failing parser and show-isolation tests**

Add to `tests/test_advisor_cli.py`:

```python
@pytest.mark.parametrize(
    ("argv", "command"),
    (
        (["validate", "diagnose", "--run", "latest"], "diagnose"),
        (["validate", "diagnose-show", "latest"], "diagnose-show"),
    ),
)
def test_diagnostic_cli_parses_frozen_commands(
    argv: list[str],
    command: str,
) -> None:
    args = build_parser().parse_args(argv)
    assert args.validate_command == command


def test_diagnose_show_does_not_construct_replay_dataset_or_network(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import crypto_quant.advisor_validation.diagnostic_runner as diagnostic_runner

    payload = {
        "schema_version": "advisor-diagnostic-report-v1",
        "diagnostic_id": "a" * 64,
        "status": "completed",
    }
    monkeypatch.setattr(
        main_agent,
        "load_agent_config",
        lambda *args, **kwargs: pytest.fail("show must not load config"),
    )
    monkeypatch.setattr(
        diagnostic_runner.DiagnosticReportWriter,
        "read",
        lambda self, reference: payload,
    )
    monkeypatch.setattr(
        diagnostic_runner,
        "ValidationReplay",
        lambda *args, **kwargs: pytest.fail("show must not construct replay"),
    )
    monkeypatch.setattr(
        diagnostic_runner,
        "DatasetStore",
        lambda *args, **kwargs: pytest.fail("show must not resolve datasets"),
    )
    result = asyncio.run(
        main_agent.main_async(
            ["--state-dir", str(tmp_path), "validate", "diagnose-show", "latest"]
        )
    )
    assert result["schema_version"] == "advisor-diagnostic-report-v1"
```

Monkeypatch `main_agent.load_agent_config` to `pytest.fail` in this test so the
show path proves it does not read configuration before dispatch.

- [ ] **Step 2: Write failing pinned-dataset and protected-state tests**

In `tests/test_advisor_validation_diagnostic_runner.py`, assert:

- the runner resolves the dataset ID only from report provenance;
- there is no CLI dataset argument;
- baseline mismatch returns `INVALID_DATA`;
- an invalid run writes no completed diagnostic;
- two runs return the same diagnostic ID and report bytes.

Extend the protected sentinel tuple in CLI/isolation tests to include:

```python
(
    "advisor_portfolio.json",
    "advisor_nav_history.json",
    "advisor-alert-state.json",
    "advisor-notifications.jsonl",
    "advisor-runs.jsonl",
)
```

- [ ] **Step 3: Run tests and observe RED**

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_cli.py \
  tests/test_advisor_validation_isolation.py \
  tests/test_advisor_validation_diagnostic_runner.py \
  -q
```

Expected: parser and import failures for missing diagnostic commands/runner.

- [ ] **Step 4: Implement the fail-closed runner**

Create `run_diagnostic(...)` that:

1. reads the pinned validation report;
2. rejects any rule other than `advisor-v1.1`;
3. resolves exactly its dataset ID;
4. runs `ValidationReplay` with `ReplayTraceCollector`;
5. verifies complete baseline parity before attribution;
6. builds advisor episodes for continuous base/stress/extreme and every eligible
   base half-year;
7. verifies every advisor fill appears in exactly one episode;
8. computes evidence and risk-matched gap;
9. writes diagnostic artifacts;
10. returns stable JSON metadata.

Map exceptions to stable redacted `INVALID_DATA` payloads.

- [ ] **Step 5: Wire CLI parsing and read-only show**

In `main_agent.build_parser()` add:

```python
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
```

Dispatch these before any live `InvestmentAdvisorAgent` construction. The show
path instantiates only `DiagnosticReportWriter(state_dir)`.

Refactor `main_async` so it parses arguments and constructs `state_dir` first.
For `validate show` and `validate diagnose-show`, call `run_validate` with
`config=None` before `load_agent_config`. Change `run_validate` to accept
`AgentConfig | None`; require a non-`None` config only for validation operations
that replay frozen rules. A missing required config returns a stable
`VALIDATION_CONFIG_REQUIRED` error rather than an assertion or raw exception.

- [ ] **Step 6: Document exact commands and limitations**

Add to README's Frozen Historical Validation section:

```text
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python main_agent.py validate diagnose --run latest
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python main_agent.py validate diagnose-show latest
```

Document that diagnostics are retrospective, contain hindsight-only markouts,
never recommend parameter values, and write only under
`state/advisor-validation/diagnostics/`.

- [ ] **Step 7: Run CLI/isolation regressions and commit**

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_cli.py \
  tests/test_advisor_validation_isolation.py \
  tests/test_advisor_validation_diagnostic_runner.py \
  -q
rg -n \
  "crypto_quant\\.(execution|oms)|advisor_portfolio\\.json|advisor_nav_history\\.json|advisor-alert-state\\.json|advisor-notifications\\.jsonl|advisor-runs\\.jsonl|sendkey|webhook|api_key|secret|token" \
  crypto_quant/advisor_validation
```

Expected: tests pass; forbidden scan has no production matches except stable
redaction constants explicitly reviewed in report/error modules.

Commit:

```bash
git add \
  crypto_quant/advisor_validation/diagnostic_runner.py \
  crypto_quant/advisor_validation/runner.py \
  main_agent.py \
  README.md \
  tests/test_advisor_cli.py \
  tests/test_advisor_validation_isolation.py \
  tests/test_advisor_validation_diagnostic_runner.py
git commit -m "feat: expose read-only advisor diagnostics"
```

---

### Task 7: Run Formal Diagnosis, Review Evidence, and Update the Draft PR

**Files:**
- Runtime only, ignored by Git: `state/advisor-validation/diagnostics/`
- Create after evidence review: `docs/superpowers/reports/2026-07-17-advisor-v11-failure-attribution.md`
- Modify only for verified in-scope defects: Task 1–6 files and tests

**Interfaces:**
- Consumes: the pinned formal v1.1 report and dataset.
- Produces: deterministic formal diagnostic artifacts and a reviewed mechanism-level findings document with zero, one, or two eligible v1.2 hypotheses.

- [ ] **Step 1: Run formatting, scoped static checks, and the full suite**

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m ruff check \
  crypto_quant/advisor/decision_diagnostics.py \
  crypto_quant/advisor/decision_core.py \
  crypto_quant/advisor_validation \
  main_agent.py \
  tests/test_advisor_decision_core.py \
  tests/test_advisor_validation_*.py \
  tests/test_advisor_cli.py
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m mypy --follow-imports=skip \
  crypto_quant/advisor/decision_diagnostics.py \
  crypto_quant/advisor/decision_core.py \
  crypto_quant/advisor_validation \
  main_agent.py
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest -q
```

Expected: scoped checks exit zero and the full suite passes. Record the exact
test count.

- [ ] **Step 2: Re-prove package isolation**

Run the forbidden scan from Task 6 and:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_validation_isolation.py \
  tests/test_advisor_validation_causality.py \
  -q
```

Expected: no forbidden dependency/state access and all isolation/causality tests
pass.

- [ ] **Step 3: Snapshot protected state and scheduler**

Record hash, size, and mtime for any present protected file:

```text
state/advisor_portfolio.json
state/advisor_nav_history.json
state/advisor-alert-state.json
state/advisor-notifications.jsonl
state/advisor-runs.jsonl
```

Record, without loading it:

```bash
launchctl print gui/$(id -u)/com.xuchenglang.crypto-advisor
```

- [ ] **Step 4: Run the formal diagnosis twice**

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python main_agent.py validate diagnose --run latest
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python main_agent.py validate diagnose-show latest
```

Hash the JSON, Markdown, and latest index. Confirm the pinned validation report
and dataset index hashes are unchanged, then run `diagnose` a second time.

Expected:

- same diagnostic ID;
- same analytical JSON and Markdown hashes;
- baseline parity matched;
- zero integrity failures;
- 11 eligible half-years represented;
- every advisor fill assigned exactly once;
- no unavailable exact horizon replaced by another candle;
- no parameter recommendation field or prose.

- [ ] **Step 5: Write the evidence findings document**

Create
`docs/superpowers/reports/2026-07-17-advisor-v11-failure-attribution.md` with:

1. pinned provenance and determinism hashes;
2. exact baseline gate failures;
3. episode and fill reconciliation counts;
4. six evidence-family results;
5. risk-matched active-return gap;
6. supporting and contradicting windows for each considered mechanism;
7. zero, one, or at most two mechanisms that meet the repeated-evidence rule;
8. explicit statement that no parameter values are proposed;
9. whether a separate v1.2 design is justified.

Do not select a mechanism unless evidence repeats in at least three negative
eligible half-years and is not isolated to one fill, symbol, or maintenance
boundary.

- [ ] **Step 6: Perform one final Task 11 review**

Review specification coverage, core behavior parity, trace causality, exact
markouts, episode reconciliation, baseline parity, benchmark alignment,
determinism, protected-state immutability, report compactness, stable errors,
and absence of parameter optimization.

Resolve every P0/P1/P2 finding with a RED regression test, minimal fix, focused
GREEN, and repeat Steps 1–4. Do not alter v1.1 rules or gates.

- [ ] **Step 7: Verify protected state and Git status**

Compare protected hashes/sizes/mtimes and launchd status with Step 3. Run:

```bash
git status --short
git diff --check
```

Expected: protected state and launchd unchanged; only the intended findings
document or review fixes are tracked.

- [ ] **Step 8: Commit findings and push only the isolated branch**

```bash
git add docs/superpowers/reports/2026-07-17-advisor-v11-failure-attribution.md
git commit -m "docs: report advisor failure attribution"
git push origin codex/alt-risk-portfolio
```

Verify the remote branch points to local `HEAD`. Keep Draft PR #1 in draft
state. Do not merge it or enable runtime services.

- [ ] **Step 9: Stop before v1.2**

Report:

- final branch and commit IDs;
- exact test/static-check evidence;
- diagnostic ID and artifact paths;
- protected-state and launchd evidence;
- eligible mechanism hypotheses, if any;
- remaining findings.

Then stop. A separate `advisor-v1.2` design and pre-registration commit are
required before any strategy change or v1.2 replay.

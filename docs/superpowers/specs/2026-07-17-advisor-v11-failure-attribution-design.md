# Advisor v1.1 Failure Attribution Design

**Date:** 2026-07-17

**Status:** Approved under the user's delegated stage-approval authority

**Baseline rule version:** `advisor-v1.1`

**Scope:** Task 11 diagnosis only; no strategy behavior changes

## 1. Objective

Build a deterministic, read-only event-attribution subsystem that explains why
the frozen `advisor-v1.1` historical validation failed its Sharpe and positive
half-year gates.

The subsystem must turn replayed decisions, fills, market states, costs, and
price paths into auditable evidence. It may identify mechanism-level hypotheses
for a future `advisor-v1.2`, but it must not search for parameters, rank
parameter values, modify acceptance gates, or change live or replay behavior.

The confirmed optimization priority for a future version is stability:

- improve cross-half-year consistency and risk-adjusted return;
- retain the existing drawdown, stress-return, data-integrity, and risk-safety
  gates;
- do not exchange higher drawdown or larger positions for headline return.

## 2. Confirmed Governance

### 2.1 Anti-overfitting protocol

All available `advisor-v1.1` history may be used for failure attribution. Before
the first formal `advisor-v1.2` replay:

1. the complete v1.2 rule and configuration must be written and committed;
2. the same six acceptance gates must remain frozen;
3. at most two independent strategy mechanisms may change;
4. the formal 2019-to-latest acceptance run may occur once;
5. a failed v1.2 must not be retuned under the same version; any later attempt
   becomes v1.3 with a new written hypothesis and provenance.

### 2.2 Approval and release boundary

The user delegated stage approval within Task 11 to the agent's best judgment.
That delegation does not authorize:

- merging `main`;
- restoring or loading launchd;
- configuring SendKey;
- initializing real holdings;
- private exchange access;
- order placement;
- weakening gates or silently changing the approved scope.

## 3. Existing Evidence

The frozen formal run is:

- dataset ID:
  `dc78eff8b4d7b3ffb4e892f5bbea713016e4ab92b9d85ef550a1e90f709cee16`;
- validation run ID:
  `9ea2b5a150a6b1bb449d9243df86582338007804499086a02a77b970f790d706`;
- verdict: `FAIL`;
- integrity failures: zero;
- base max drawdown: 7.42%, gate passed;
- stress total return: positive, gate passed;
- unsafe risk increases: zero, gate passed;
- eligible half-years: 11, gate passed;
- strategy Sharpe: 0.636 versus 0.947 risk-matched, gate failed;
- positive eligible half-years: 4 of 11, or 36.36%, gate failed.

The diagnosis must preserve this baseline and must fail closed if its replayed
metrics do not match the pinned report.

## 4. Architecture

### 4.1 Pure attribution module

Add a focused module under `crypto_quant/advisor_validation/` responsible only
for:

- segmenting fills into symbol-level holding episodes;
- computing episode cash-flow and cost evidence;
- calculating fixed-horizon entry and exit markouts;
- aggregating evidence by symbol, half-year, market state, and structured
  decision category;
- producing deterministic diagnostic contracts.

It may depend on validation contracts, replay results, simulation records, and
public historical bars. It must not import live portfolio, notification,
execution, OMS, private-account, or scheduling modules.

### 4.2 Structured trace collector

Diagnostic replay enables an optional pure trace collector. For each symbol and
decision it records:

- advice run ID and decision time;
- frozen market state and advice action;
- allocation before the decision and approved target;
- risk-breaker, correlation-veto, and portfolio-cap outcomes;
- the human-readable reason retained as evidence.

Decision categories are derived only from these structured fields. The
diagnostic code must not parse human-readable reason text. Running replay
without the collector must produce a byte-identical v1.1 analytical result.

### 4.3 Diagnostic runner

The runner resolves:

1. one existing validation report;
2. the exact immutable dataset named by that report;
3. the frozen config hash and rule version;
4. a fresh in-memory replay of the same baseline.

Before attribution, it compares run identity, dataset identity, rule version,
config hash, metrics, gates, and verdict with the pinned report. Any mismatch
returns `INVALID_DATA` with a stable error code; diagnosis never proceeds on a
different analytical baseline.

### 4.4 Reports

Diagnostic artifacts live only under:

`state/advisor-validation/diagnostics/`

Each completed run writes:

- canonical JSON evidence;
- a compact Markdown summary;
- an atomic `latest.json` index.

The `diagnostic_id` is a SHA-256 over the diagnostic schema version, validation
run ID, dataset ID, rule version, config hash, and fixed diagnostic contract.
Runtime timestamps do not affect analytical identity.

## 5. Event Model

### 5.1 Holding episode

A holding episode is defined independently for BTC and ETH:

- it starts when a buy changes quantity from zero to positive;
- later buys, partial sells, target changes, and state transitions remain in
  the same episode;
- it ends when quantity returns to zero;
- an open position at a window or dataset boundary ends as a marked-open
  episode, not as a synthetic sale.

Continuous and independent half-year replays remain separate populations.
Events must never cross a half-year replay reset.

### 5.2 Episode evidence

Each episode records:

- symbol, replay label, scenario, start, end, and open/closed status;
- originating and terminal advice run IDs;
- ordered fills with side, reason code, target, reference price, executed
  notional, fee, and slippage;
- entry, add, reduce, and exit counts;
- holding duration;
- gross reference-price cash flow;
- total fees, total slippage, and net marked or realized PnL;
- maximum and average allocation;
- market-state time shares;
- structured decision-category counts;
- peak favorable and adverse marked PnL observed during the episode.

Gross evidence uses reference prices. Net evidence uses the already simulated
adverse fill prices and fees. The diagnostic layer must not execute a second
portfolio model with different fill semantics.

At each completed hourly close inside an episode:

- gross marked PnL equals cumulative reference-price sell proceeds, plus current
  quantity times the close, minus cumulative reference-price buy notional;
- net marked PnL equals cumulative simulated sell proceeds after fees, plus
  current quantity times the close, minus cumulative simulated buy cash paid
  including fees;
- favorable and adverse excursion are the maximum and minimum of that marked
  path;
- ratio fields divide by cumulative reference-price buy notional and remain
  undefined when that denominator is zero.

For a closed episode, terminal net PnL must reconcile exactly with the
simulator's realized cash flows. An open episode remains marked and is never
assigned hypothetical liquidation costs.

### 5.3 Fixed-horizon timing evidence

Every fill may receive price markouts at exactly:

- 24 hours;
- 72 hours;
- 168 hours.

Because historical bar timestamps identify candle opens, an `N`-hour markout
uses the close of the 1h candle whose open is
`eligible_fill_time + N hours - 1 hour`. That close is visible exactly `N`
hours after the fill. For buys, markout measures that close relative to the
reference entry price. For sells, it measures that close relative to the
reference exit price. These observations help distinguish adverse entry
timing, delayed risk reduction, and potentially premature exits.

If the exact observation candle is unavailable because of a frozen maintenance
hour or cutoff, that horizon is `unavailable`. No nearest-neighbor lookup,
interpolation, or synthetic candle is permitted.

### 5.4 Risk-matched benchmark gap

The failed Sharpe gate requires an explicit comparison with the frozen
risk-matched benchmark. On aligned daily NAV timestamps, the diagnostic records:

- advisor return minus benchmark return;
- advisor and benchmark drawdown;
- advisor gross crypto allocation and its cash reserve;
- the cumulative active-return difference by eligible half-year;
- the same difference grouped by the advisor's frozen market-state labels.

This is descriptive active-return attribution. It must not assume that the
advisor could have known or copied the benchmark's later performance.

## 6. Hindsight and Causality Boundary

Post-event prices are diagnostic hindsight. They must be computed only after
the frozen replay has completed and must never be passed to:

- `AdvisorDecisionCore`;
- `SignalFusionEngine`;
- `RiskPolicy`;
- market-state calculation;
- target allocation or fill simulation.

The report must label markouts and favorable/adverse excursions as
`hindsight_only`. They support hypotheses but do not prove that a different
rule would have produced the counterfactual result.

Tests must mechanically demonstrate that changing post-event-only candles
cannot change any baseline advice, fill, metric, gate, or run ID before the
changed candle becomes causally visible.

## 7. Fixed Failure-Evidence Families

The diagnostic schema uses six fixed evidence families:

1. **Entry timing** — buy markouts and early episode adverse excursion.
2. **Exit timing** — pre-exit drawdown and sell markouts.
3. **Churn and cost drag** — repeated allocation changes, turnover, fees, and
   slippage within an episode.
4. **Sizing path** — allocation added before losses or reduced before gains,
   described factually without recommending a target percentage.
5. **Regime exposure** — allocation time and PnL contribution by frozen market
   state.
6. **Portfolio interaction** — BTC/ETH overlap, correlation vetoes, combined
   cap effects, and risk-breaker reductions.

The implementation may not invent extra families after inspecting the formal
output. New families require a new diagnostic schema and written amendment.

## 8. Aggregation and Hypothesis Eligibility

Reports aggregate every evidence family across:

- continuous versus independent half-year replay;
- BTC, ETH, and combined portfolio;
- positive versus negative eligible half-years;
- frozen market-state labels;
- base, stress, and extreme cost scenarios where applicable.

A mechanism may be carried into the future v1.2 design only when:

- its evidence direction repeats in at least three negative eligible
  half-years;
- it is not explained solely by one missing-data or maintenance boundary;
- it is not dependent on one isolated fill;
- the report shows both supporting and contradicting windows;
- the conclusion describes a mechanism, not a parameter value.

At most two mechanisms may be selected. Selection is a reviewed design decision,
not an automatic optimizer output.

## 9. CLI Contract

Extend the isolated validation CLI with:

```text
validate diagnose --run latest
validate diagnose-show latest
```

`diagnose` resolves the dataset exclusively through the pinned validation
report. The caller cannot substitute a different dataset.

`diagnose-show` reads only an existing local diagnostic artifact. It must not
load config secrets, contact the network, read live state, or rerun replay.

Both commands return stable redacted errors and exit non-zero on
`INVALID_DATA`.

## 10. Output Contract

The compact JSON report contains:

- schema and diagnostic IDs;
- pinned validation and dataset provenance;
- baseline parity evidence;
- exclusion and limitation disclosures;
- episode counts and summaries;
- fixed-horizon markout distributions;
- evidence-family aggregates;
- risk-matched active-return and exposure-gap aggregates;
- supporting and contradicting window labels;
- integrity failures;
- no `parameter_recommendations` field or equivalent parameter-ranking output.

Raw hourly bars and complete raw NAV arrays are not embedded. Detailed episode
records are complete and deterministic. The fixed
`MAX_DIAGNOSTIC_EPISODES = 10_000` limit is an integrity guard: exceeding it
returns `DIAGNOSTIC_EVENT_LIMIT_EXCEEDED` and writes no completed artifact.
Evidence is never silently sampled or truncated.

The Markdown report states that it is retrospective research evidence and not
an instruction to buy, sell, or change parameters.

## 11. Error Handling

Stable failure codes include:

- `DIAGNOSTIC_REPORT_NOT_FOUND`;
- `DIAGNOSTIC_BASELINE_MISMATCH`;
- `DIAGNOSTIC_DATASET_MISMATCH`;
- `DIAGNOSTIC_UNSUPPORTED_RULE_VERSION`;
- `DIAGNOSTIC_INVALID_EVENT_CHAIN`;
- `DIAGNOSTIC_EVENT_LIMIT_EXCEEDED`;
- `DIAGNOSTIC_SERIALIZATION_FAILED`;
- `DIAGNOSTIC_WRITE_FAILED`.

Dataset integrity and causality failures retain `INVALID_DATA` precedence.
Public errors must not contain paths, credentials, URLs with query strings, raw
exceptions, or environment values.

## 12. Testing Strategy

Implementation follows TDD and includes:

- episode segmentation for open, closed, partial-reduction, and multi-add paths;
- gross/net PnL and cost reconciliation against the simulator;
- exact 24h/72h/168h markouts;
- maintenance-hour and cutoff unavailability without interpolation;
- event boundaries at half-year resets;
- structured decision-category and market-state aggregation;
- risk-matched daily active-return reconciliation;
- deterministic diagnostic IDs and byte-stable JSON;
- baseline mismatch fail-closed behavior;
- hindsight mutation tests proving no replay influence;
- protected-state sentinels and forbidden-import scans;
- `diagnose-show` no-network/no-replay tests;
- compact report size and event-limit fail-closed tests;
- full offline regression suite.

## 13. Acceptance Criteria

Task 11 diagnosis is complete only when:

- the baseline parity check matches the pinned v1.1 formal report;
- every eligible half-year is represented;
- every fill belongs to exactly one valid symbol episode;
- cost and PnL totals reconcile exactly;
- fixed-horizon missing data is explicit and unsynthesized;
- diagnostic output is deterministic across two runs;
- no parameter search or recommendation exists;
- live portfolio, NAV, audit, alert, notification, launchd, and Git main state
  remain unchanged;
- the report presents supporting and contradicting evidence for each eligible
  mechanism hypothesis;
- no P0, P1, or P2 review findings remain.

After Task 11 completes, a separate written `advisor-v1.2` design may select no
more than two eligible mechanisms. That design must be committed before any
v1.2 implementation or formal replay begins.

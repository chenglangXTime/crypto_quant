# Advisor Historical Validation Design

**Date:** 2026-07-15

**Status:** Approved design; awaiting written-spec review

**Rule version under test:** `advisor-v1.1`

## 1. Objective

Build a deterministic, read-only historical validation system for the current
BTC/USDT and ETH/USDT advisor rules. The validator must answer whether the
frozen `advisor-v1.1` policy has useful risk-adjusted behavior across multiple
market cycles after conservative costs, without optimizing parameters or
weakening the live advisor's safety boundary.

The validator is research infrastructure. It must not place orders, connect to
private exchange accounts, modify the user's live portfolio state, or claim
that historical performance guarantees future returns.

## 2. Confirmed Scope

- Historical period: 2019-01-01 through the latest complete
  Asia/Shanghai calendar day.
- Strategy symbols: BTC/USDT and ETH/USDT only.
- Valuation-only assets: excluded from historical strategy evaluation.
- Parameters: frozen at `advisor-v1.1`; no search, fitting, ranking, or
  automatic calibration.
- Evaluation: one continuous simulation plus independent six-month
  out-of-sample windows.
- Decision schedule: 00:00, 04:00, 08:00, 12:00, 16:00, and 20:00
  Asia/Shanghai.
- Outputs: deterministic JSON and readable Markdown with explicit
  `PASS`, `FAIL`, or `INVALID_DATA` status.

## 3. Safety and Isolation Boundary

Historical validation lives under `crypto_quant/advisor_validation/` and may
import deterministic types and rule engines from `crypto_quant/advisor/`.

It must not import:

- `crypto_quant.execution`;
- order management or exchange execution adapters;
- private-account clients;
- live or paper-trading workbench code;
- notification credentials or sinks.

The validator operates on a normalized research portfolio rather than the
user's real holdings. It must never read or write:

- `state/advisor_portfolio.json`;
- live NAV history;
- alert state;
- notification audit state.

The seven valuation-only assets remain risk-accounting inputs for the live
advisor only. Historical backtesting of those assets is out of scope.

## 4. Architecture

### 4.1 Historical data store

`history_data.py` downloads and caches official public Binance spot 1h K-line
data through the reachable read-only market-data endpoint. It produces a
versioned dataset manifest and immutable yearly symbol partitions.

### 4.2 Deterministic aggregation

`aggregation.py` derives 4h and 1d candles only from completed 1h candles.
Four-hour candles use exchange UTC boundaries, which remain aligned with the
confirmed four-hour Asia/Shanghai schedule. Daily candles close at 00:00 UTC,
matching the 08:00 Asia/Shanghai daily brief.

### 4.3 Advisor rule replay

`replay.py` advances one hour at a time and invokes the existing
`MarketStateEngine`, `SignalFusionEngine`, and `RiskPolicy` only at configured
decision times. Live and historical paths must share the deterministic advice
logic and portfolio target clamping; the validator must not maintain a copied
or simplified strategy implementation.

If the required shared decision logic cannot be called without network or
state side effects, it will be extracted into a pure advisor decision
component used by both the live agent and the validator. This refactor must not
change live behavior and requires parity tests before replay work proceeds.

### 4.4 Research portfolio simulator

`simulation.py` converts structured target allocations into hypothetical
portfolio changes without creating order objects. It tracks USDT cash, BTC,
ETH, fees, slippage, turnover, NAV, and drawdown using `Decimal` arithmetic.

### 4.5 Benchmarks and analytics

`benchmarks.py` builds fixed comparison portfolios. `analytics.py` computes
performance, cost, robustness, and gate results from daily NAV observations.

### 4.6 Reports

`report.py` writes the normalized run contract and a human-readable summary.
Reports contain evidence and limitations, not trading instructions.

## 5. Data Acquisition and Dataset Identity

The cache root is:

`state/advisor-validation/datasets/`

Each dataset contains BTC/USDT and ETH/USDT yearly 1h partitions plus a
manifest with:

- dataset schema version;
- symbol and interval;
- first and last open timestamps;
- row count;
- public source name;
- retrieval timestamp;
- SHA-256 for every partition;
- detected gaps, duplicates, conflicts, and invalid rows;
- one deterministic `dataset_id` derived from normalized content hashes.

Acquisition is paginated and bounded. A partial download is written to a
temporary path and promoted atomically only after validation succeeds. An
interrupted or invalid refresh must not replace the last valid dataset.

`latest` resolves through an atomic local index containing a dataset ID; the
run records the resolved ID and never silently changes datasets mid-run.

The latest cutoff is the beginning of the current Asia/Shanghai day. Any 1h
candle not fully closed before that cutoff is excluded.

## 6. Dataset Validation

Every accepted 1h partition must satisfy:

- timezone-aware UTC timestamps;
- exact one-hour ordering;
- no duplicate timestamp;
- finite, positive OHLC prices;
- `low <= open/close <= high`;
- non-negative volume;
- exact configured symbol and interval;
- no unexpected gap inside the scored period.

Conflicting duplicates, missing scored-period bars, malformed partitions, or
manifest hash mismatches produce `INVALID_DATA`. Prices are never interpolated
for simulated execution.

Insufficient warm-up history does not invalidate the dataset. The affected
initial period is excluded until all configured 1h, 4h, and 1d lookbacks are
complete.

## 7. Replay and No-Lookahead Semantics

At a decision timestamp `T`:

1. The replay exposes only 1h candles whose close time is at or before `T`.
2. It builds 4h and 1d series only from those completed candles.
3. It calculates market state, current simulated allocation, risk state, and
   structured BTC/ETH advice.
4. It records the advice before any later price is made visible.
5. A resulting allocation change is eligible at the open of the 1h candle
   beginning at `T + 1 hour`.

No same-candle close or next-candle high/low may determine the fill. A fill is
skipped if the required next-hour candle is absent or invalid. A test-only
lookahead sentinel must fail if any future candle is accessed.

The continuous simulation starts after warm-up and runs without resetting.
Independent out-of-sample windows use calendar half-years: January-June and
July-December. Each eligible window starts with the same normalized portfolio
and frozen configuration. Windows with incomplete warm-up or incomplete
calendar coverage are reported but excluded from the pass ratio.

## 8. Portfolio and Fill Model

Each simulation begins with NAV 100,000 USDT and no crypto holdings. The live
personal portfolio is not used.

Target semantics remain the live advisor's semantics:

- BTC maximum: 35% of current NAV;
- ETH maximum: 35% of current NAV;
- combined BTC/ETH maximum: 60% of current NAV;
- no leverage, borrowing, shorting, or negative cash.

At the eligible next-hour open, the simulator computes the notional difference
between current and target allocation. Buys receive adverse positive slippage;
sells receive adverse negative slippage. Fees are charged on executed
notional. Sells execute before buys, and buys are reduced deterministically if
available cash cannot fund the complete target plus costs.

Data-quality or risk-veto states may preserve or reduce exposure but must never
create a risk increase. Every simulated allocation change retains the advice
run ID, decision time, eligible fill time, target, fill price, cost, and reason
code.

## 9. Cost Scenarios

Every dataset is evaluated under the same three fixed scenarios:

| Scenario | One-way fee | One-way slippage | Role |
|---|---:|---:|---|
| Base | 0.10% | 0.05% | Primary performance and drawdown gate |
| Stress | 0.20% | 0.10% | Positive-net-return gate |
| Extreme | 0.50% | 0.25% | Informational sensitivity report |

All scenarios retain the one-hour confirmation delay. Results must not reuse
fills computed under a different cost scenario.

## 10. Benchmarks

All benchmarks use the same dataset, valuation timestamps, starting NAV, and
applicable transaction costs.

### 10.1 Raw market references

- 100% BTC buy and hold;
- 100% ETH buy and hold;
- 50% BTC / 50% ETH buy and hold.

These references intentionally exceed the advisor's 60% risk budget and are
reported for context. They are not the hard-gate comparator.

### 10.2 DCA reference

The DCA reference reserves 40% in USDT and divides the remaining 60% equally
between BTC and ETH. The continuous simulation deploys that risk budget in 12
equal monthly tranches beginning at its first eligible decision. Each
six-month window uses six equal monthly tranches. The benchmark uses the same
next-hour execution and cost model and receives no external cash contributions.

### 10.3 Risk-matched comparator

The hard-gate comparator holds 30% BTC, 30% ETH, and 40% USDT, rebalancing at
the first eligible decision of each calendar quarter. It uses the same fill
delay, fee, and slippage rules as the advisor simulation.

## 11. Metrics and Market-State Attribution

Daily NAV observations are sampled at 08:00 Asia/Shanghai. Metrics include:

- total and annualized return;
- annualized volatility;
- maximum drawdown and recovery duration;
- Sharpe ratio with zero risk-free rate;
- Calmar ratio;
- positive six-month-window ratio;
- turnover and executed notional;
- total fee and slippage cost;
- advice count, allocation-change count, and skipped-fill count;
- time and return contribution by existing advisor market state;
- count of attempted and blocked risk increases during degraded data.

Annualization uses 365 calendar days. Ratios with an undefined denominator are
reported as `null`, never infinity or an invented zero.

## 12. Verdict Contract

The overall verdict is `INVALID_DATA` if any dataset-integrity or replay
causality requirement fails.

Otherwise `advisor-v1.1` receives `PASS` only when every mandatory gate passes:

1. Base-scenario continuous maximum drawdown is at most 10%.
2. Stress-scenario continuous net total return is strictly positive.
3. Base-scenario Sharpe ratio is at least the risk-matched 60/40 comparator's
   Sharpe ratio.
4. At least 60% of eligible six-month windows have positive net return in the
   base scenario.
5. No simulated risk increase occurs while market or portfolio data quality is
   degraded or a drawdown breaker is active.
6. At least eight complete six-month windows are eligible, preventing a pass on
   an insufficient sample.

An undefined mandatory metric, including Sharpe ratio with zero return
variance, fails its gate rather than receiving an invented value.

If any gate fails, the verdict is `FAIL`. Raw return may be lower than a fully
invested buy-and-hold reference without causing failure. The objective is
controlled drawdown and useful risk-adjusted behavior, not maximum historical
profit.

A failed result must not trigger automatic parameter changes. It reports the
failed gates, affected periods, and evidence for a later explicitly approved
calibration design.

## 13. CLI and Output Contract

The read-only entry point adds:

```bash
.venv/bin/python main_agent.py validate fetch \
  --from 2019-01-01 --to latest

.venv/bin/python main_agent.py validate run \
  --dataset latest

.venv/bin/python main_agent.py validate show latest
```

Run artifacts are stored under:

- `state/advisor-validation/runs/<validation_run_id>.json`
- `state/advisor-validation/runs/<validation_run_id>.md`

The JSON contract records:

- validation schema version and run ID;
- dataset ID and manifest hashes;
- Git commit, Python version, rule version, and normalized config hash;
- cost and fill assumptions;
- full-period, rolling-window, regime, and benchmark results;
- individual gate statuses and evidence;
- overall verdict and explicit limitations.

`validate show latest` reads the last completed artifact. It does not fetch
data or rerun validation.

## 14. Failure Handling and Audit Safety

- Network failures use bounded retries and timeouts during `fetch` only.
- Offline `run` never silently accesses the network.
- Invalid or incomplete data cannot produce a partial `PASS`.
- Failed report writes do not corrupt the last completed artifact.
- Stable error codes replace raw exception strings, response bodies, and full
  request URLs.
- Credentials, environment values, private portfolio notes, and notification
  payloads are excluded from manifests and reports.
- The live advisor continues operating independently if validation data or
  reports are damaged.

## 15. Test and Acceptance Strategy

### 15.1 Unit tests

- paginated acquisition, resume behavior, atomic promotion, and manifest hash;
- gaps, duplicate conflicts, invalid OHLC, non-finite values, and corrupt cache;
- 1h-to-4h/1d aggregation boundaries;
- Asia/Shanghai decision schedule;
- warm-up exclusion and half-year windows;
- no-lookahead sentinel and next-hour fill timing;
- adverse slippage, fees, cash limits, and deterministic sell-before-buy order;
- benchmark construction and daily analytics;
- every verdict gate at exact boundaries.

### 15.2 Integration tests

- a fixed offline BTC/ETH fixture covering trend, decline, consolidation, and
  a crash;
- identical dataset and config produce byte-stable normalized JSON values,
  excluding explicitly volatile metadata such as wall-clock runtime;
- live and replay decision-core parity for the same completed bars and
  portfolio state;
- interrupted acquisition preserves the previous valid dataset;
- invalid data returns `INVALID_DATA` without a result curve;
- advisor validation source contains no execution, OMS, private-account, or
  credential imports.

The multi-year public dataset is not committed and is not required for normal
CI. Formal personal acceptance requires downloading the pinned dataset,
running all three cost scenarios, and preserving the resulting dataset ID and
validation artifacts locally.

## 16. Out of Scope

- automatic parameter optimization or selection;
- historical strategy advice for valuation-only assets;
- live, paper, or simulated order objects;
- private exchange data or account history;
- tax, staking, lending, leverage, derivatives, or short selling;
- external news, social, or macro replay;
- automatic changes to live risk limits after a failed validation;
- claims of guaranteed or expected future profit.

## 17. Completion Criteria

This phase is complete only when:

1. the written implementation plan is approved;
2. unit and integration tests pass;
3. the 2019-to-latest dataset passes integrity checks;
4. the frozen `advisor-v1.1` validation completes under all cost scenarios;
5. JSON and Markdown artifacts contain reproducible evidence;
6. the verdict is reported honestly, whether `PASS`, `FAIL`, or
   `INVALID_DATA`;
7. the live advisor remains read-only and its existing behavior and tests stay
   unchanged except for any explicitly tested shared-core extraction.

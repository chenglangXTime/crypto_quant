# Advisor Historical Validation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a deterministic, read-only historical validator that decides whether the frozen `advisor-v1.1` BTC/ETH policy passes the approved risk-adjusted gates from 2019-01-01 through the latest complete Asia/Shanghai day.

**Architecture:** Extract the live agent's deterministic portfolio-decision path into a pure shared component, then replay that exact component over an immutable validated 1h dataset. Keep acquisition, aggregation, simulation, benchmarks, analytics, and reporting in the isolated `crypto_quant/advisor_validation/` package; validation never constructs the live portfolio agent or imports execution, private-account, notification, or OMS code.

**Tech Stack:** Python 3.11, standard-library `dataclasses`, `Decimal`, `hashlib`, `json`, `pathlib`, `zoneinfo`, existing advisor rule engines, existing async `HttpJsonClient`, pytest/pytest-asyncio, mypy, and ruff.

## Global Constraints

- Execute this plan with one Agent only. The approved workflow selects `superpowers:executing-plans`; do not spawn sub-agents.
- Use strict TDD for every behavior change: add one focused failing test, run it and record the expected failure, implement the minimum code, rerun the focused test, then run the relevant regression slice.
- Keep the Advisor read-only. Do not create orders, import execution or OMS modules, contact private exchange endpoints, send notifications, or read/write live portfolio/NAV/alert/audit files.
- Freeze the evaluated rule version and parameters at `advisor-v1.1`. Do not search, fit, rank, auto-calibrate, or mutate parameters after a failed result.
- Keep all work in `/private/tmp/BIBI-codex-alt-risk` on `codex/alt-risk-portfolio`. Do not modify `main`, restore launchd, initialize real holdings, or push GitHub until every task and the final validation pass succeeds and the user separately authorizes those actions.
- Preserve `Decimal` arithmetic for prices, quantities, allocations, costs, and NAV. Floating-point values may be used only inside explicitly tested statistical transforms, then converted to finite serialized decimals or `null`.
- Make output deterministic: stable symbol ordering, stable timestamp ordering, canonical JSON, stable reason/error codes, and no raw URL, exception, credential, or local secret in reports.
- Run exactly one review after all implementation and verification tasks. There is no mid-plan review.
- Commit after each green task using the exact commit message listed below. Do not combine tasks into an unreviewable final commit.

---

## Task 1: Extract and Parity-Test the Pure Advisor Decision Core

**Files:**

- Create: `crypto_quant/advisor/decision_core.py`
- Create: `tests/test_advisor_decision_core.py`
- Modify: `crypto_quant/advisor/agent.py`
- Modify: `tests/test_advisor_orchestration.py`

- [x] **Step 1: Write the failing pure-core parity tests**

Create fixtures with GOOD BTC/ETH `MarketSeries`, deterministic `MultiSymbolState`, fixed positions, fixed drawdowns, and a fixed UTC decision time. Test these contracts:

```python
def test_decision_core_matches_live_agent_portfolio_decision() -> None:
    agent, batch, states, portfolio = build_decision_fixture()
    expected = expected_portfolio_advice_fixture()
    live = agent._generate_advice(
        states,
        batch,
        portfolio.current_positions,
        portfolio.portfolio_brief,
        portfolio.correlation,
        portfolio.now,
    )

    core = AdvisorDecisionCore(agent.config)
    actual = core.generate(
        market_states=states,
        batch=batch,
        portfolio=DecisionPortfolioState(
            current_positions=portfolio.current_positions,
            crypto_ratio=portfolio.portfolio_brief.crypto_ratio,
            valuation_only_ratio=portfolio.portfolio_brief.valuation_only_ratio,
            daily_drawdown_pct=portfolio.portfolio_brief.daily_drawdown_pct,
            max_drawdown_pct=portfolio.portfolio_brief.max_drawdown_pct,
            valuation_available=True,
            held_symbols=frozenset(),
        ),
        correlation=portfolio.correlation,
        now=portfolio.now,
        recent_pnls=(),
    )

    assert live == expected
    assert actual == expected


def test_decision_core_never_increases_risk_when_quality_is_degraded() -> None:
    core, batch, states, portfolio, now = build_degraded_fixture()
    result = core.generate(
        market_states=states,
        batch=batch,
        portfolio=portfolio,
        correlation=None,
        now=now,
        recent_pnls=(),
    )

    assert all(
        advice.target_position_pct <= portfolio.current_positions[symbol]
        for symbol, advice in result.symbol_advices.items()
    )
```

- [x] **Step 2: Run the focused tests and confirm RED**

Run:

```bash
.venv/bin/python -m pytest tests/test_advisor_decision_core.py -q
```

Expected: collection fails with `ModuleNotFoundError: crypto_quant.advisor.decision_core`.

- [x] **Step 3: Introduce the side-effect-free input contract and decision core**

Create the public contract below. Move the existing bodies of `_generate_advice`, `_clamp_portfolio_targets`, `_cash_ratio_suggestion`, and `_combined_quality_status` into `AdvisorDecisionCore` without changing branch order, reason text, action selection, cap arithmetic, or next-check calculation.

```python
@dataclass(frozen=True, slots=True)
class DecisionPortfolioState:
    current_positions: Mapping[str, Decimal]
    crypto_ratio: Decimal
    valuation_only_ratio: Decimal
    daily_drawdown_pct: Decimal
    max_drawdown_pct: Decimal
    valuation_available: bool
    held_symbols: frozenset[str]


class AdvisorDecisionCore:
    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self.fusion_engine = SignalFusionEngine(
            max_position_pct=config.portfolio.max_position_pct,
            max_total_crypto_pct=config.portfolio.max_total_crypto_pct,
            **asdict(config.signal_fusion),
        )
        self.risk_policy = RiskPolicy(config.portfolio, config.risk)

    def generate(
        self,
        *,
        market_states: MultiSymbolState,
        batch: Mapping[str, Mapping[str, MarketSeries]],
        portfolio: DecisionPortfolioState,
        correlation: Decimal | None,
        now: datetime,
        recent_pnls: Sequence[Decimal],
    ) -> PortfolioAdvice:
        """Return structured advice using only supplied deterministic inputs."""
```

The core must not import `InvestmentAdvisorAgent`, `PortfolioTracker`, data providers, execution modules, notification modules, or filesystem APIs. It receives `recent_pnls` and `held_symbols` explicitly so it never reaches into live state.

- [x] **Step 4: Route the live agent through the shared core**

In `InvestmentAdvisorAgent.__init__` create one `AdvisorDecisionCore`. Replace `_generate_advice` internals with a compatibility wrapper so existing callers and tests remain stable:

```python
return self.decision_core.generate(
    market_states=market_states,
    batch=batch,
    portfolio=DecisionPortfolioState(
        current_positions=current_positions,
        crypto_ratio=portfolio_brief.crypto_ratio,
        valuation_only_ratio=portfolio_brief.valuation_only_ratio,
        daily_drawdown_pct=portfolio_brief.daily_drawdown_pct,
        max_drawdown_pct=portfolio_brief.max_drawdown_pct,
        valuation_available=portfolio_brief.valuation_status == "available",
        held_symbols=frozenset(self._nonzero_position_symbols()),
    ),
    correlation=correlation,
    now=now,
    recent_pnls=tuple(self._recent_pnl_values(now)),
)
```

Delete the duplicated private clamp/cash/quality implementations from the agent after all call sites use the core. Keep state analysis and market fetching in the live agent.

- [x] **Step 5: Run parity and live regressions**

Run:

```bash
.venv/bin/python -m pytest tests/test_advisor_decision_core.py tests/test_advisor_orchestration.py tests/test_advisor_risk_policy.py tests/test_advisor_signal_fusion.py -q
```

Expected: all tests pass and the exact live/core `PortfolioAdvice` equality assertion is green.

- [x] **Step 6: Commit Task 1**

```bash
git add crypto_quant/advisor/decision_core.py crypto_quant/advisor/agent.py tests/test_advisor_decision_core.py tests/test_advisor_orchestration.py
git commit -m "refactor: extract pure advisor decision core"
```

---

## Task 2: Define Frozen Validation Contracts and Enforce the Isolation Boundary

**Files:**

- Create: `crypto_quant/advisor_validation/__init__.py`
- Create: `crypto_quant/advisor_validation/contracts.py`
- Create: `crypto_quant/advisor_validation/errors.py`
- Create: `tests/test_advisor_validation_contracts.py`
- Create: `tests/test_advisor_validation_isolation.py`

- [x] **Step 1: Write failing contract and import-boundary tests**

Test frozen constants, scenario values, canonical serialization, undefined metrics, rejection of a non-`advisor-v1.1` or parameter-drifted config, and package imports:

```python
def test_frozen_validation_contract() -> None:
    assert RULE_VERSION == "advisor-v1.1"
    assert STRATEGY_SYMBOLS == ("BTC/USDT", "ETH/USDT")
    assert STARTING_NAV == Decimal("100000")
    assert BASE_COST == CostScenario("base", Decimal("0.0010"), Decimal("0.0005"))
    assert STRESS_COST == CostScenario("stress", Decimal("0.0020"), Decimal("0.0010"))
    assert EXTREME_COST == CostScenario("extreme", Decimal("0.0050"), Decimal("0.0025"))


def test_validation_package_has_no_forbidden_imports() -> None:
    forbidden = (
        "crypto_quant.execution",
        "crypto_quant.oms",
        "crypto_quant.advisor.notification",
        "crypto_quant.advisor.portfolio_tracker",
        "crypto_quant.workbench",
    )
    imported = imports_under(Path("crypto_quant/advisor_validation"))
    assert not any(name.startswith(forbidden) for name in imported)


def test_validation_refuses_parameter_drift() -> None:
    changed = replace(frozen_agent_config(), rule_version="advisor-v1.2")
    with pytest.raises(ValidationError, match="VALIDATION_CONFIG_MISMATCH"):
        assert_frozen_config(changed)
```

Also inspect string literals and assert the package does not name `advisor_portfolio.json`, `advisor_nav_history.json`, `advisor-alert-state.json`, or `advisor-notifications.jsonl`.

- [x] **Step 2: Run the focused tests and confirm RED**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_contracts.py tests/test_advisor_validation_isolation.py -q
```

Expected: collection fails because the validation package does not exist.

- [x] **Step 3: Implement immutable contracts and stable failure codes**

Define these exact enums and value objects:

```python
class ValidationVerdict(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    INVALID_DATA = "INVALID_DATA"


class DataFailureCode(str, Enum):
    CONFIG_MISMATCH = "VALIDATION_CONFIG_MISMATCH"
    DOWNLOAD_FAILED = "DATA_DOWNLOAD_FAILED"
    MALFORMED_ROW = "DATA_MALFORMED_ROW"
    INVALID_OHLCV = "DATA_INVALID_OHLCV"
    DUPLICATE_TIMESTAMP = "DATA_DUPLICATE_TIMESTAMP"
    CONFLICTING_DUPLICATE = "DATA_CONFLICTING_DUPLICATE"
    MISSING_BAR = "DATA_MISSING_BAR"
    HASH_MISMATCH = "DATA_HASH_MISMATCH"
    MANIFEST_MISMATCH = "DATA_MANIFEST_MISMATCH"
    FUTURE_ACCESS = "REPLAY_FUTURE_ACCESS"
    INCOMPLETE_FILL_BAR = "REPLAY_INCOMPLETE_FILL_BAR"


@dataclass(frozen=True, slots=True)
class CostScenario:
    name: str
    fee_rate: Decimal
    slippage_rate: Decimal


@dataclass(frozen=True, slots=True)
class GateResult:
    name: str
    passed: bool
    actual: str | None
    threshold: str
    evidence: tuple[str, ...]
```

Add frozen constants for schedule hours `(0, 4, 8, 12, 16, 20)`, starting NAV, 35% per-symbol cap, 60% combined cap, three cost scenarios, 365-day annualization, 10% drawdown gate, 60% positive-window gate, and minimum eight eligible windows.

Implement `assert_frozen_config(config)` against the approved decision inputs: rule version, ordered strategy symbols, portfolio policy, market-state parameters, signal-fusion parameters, risk policy, data-quality lookbacks, and schedule timezone/interval. Build `normalized_config_hash(config)` from canonical JSON of those fields plus the validation constants. Exclude valuation-only assets, notification settings, paths, timestamps, and credentials from the hash because they are outside the historical decision contract. Validation must stop with stable code `VALIDATION_CONFIG_MISMATCH` rather than evaluating a drifted config.

`ValidationError` accepts a `DataFailureCode` and safe context fields only. Its public serialization returns `{ "error_code": code.value, "context": sorted_context }` and never includes `repr(exc)`, a URL, headers, or credentials.

- [x] **Step 4: Run contract and isolation tests**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_contracts.py tests/test_advisor_validation_isolation.py -q
```

Expected: all tests pass.

- [x] **Step 5: Commit Task 2**

```bash
git add crypto_quant/advisor_validation tests/test_advisor_validation_contracts.py tests/test_advisor_validation_isolation.py
git commit -m "feat: define advisor validation contracts"
```

---

## Task 3: Build the Immutable Dataset Store and Integrity Validator

**Files:**

- Create: `crypto_quant/advisor_validation/history_data.py`
- Create: `tests/test_advisor_validation_history_data.py`
- Create: `tests/fixtures/advisor_validation/history/BTCUSDT-1h-2025.jsonl`
- Create: `tests/fixtures/advisor_validation/history/ETHUSDT-1h-2025.jsonl`

- [x] **Step 1: Write failing row-validation, manifest, and atomic-promotion tests**

Cover timezone awareness, exact one-hour ordering, duplicate/conflicting rows, finite positive prices, OHLC bounds, non-negative volume, exact symbol/interval, missing scored bars, hash mismatch, immutable yearly partitions, deterministic IDs, and atomic `latest` behavior.

```python
def test_invalid_refresh_does_not_replace_latest(tmp_path: Path) -> None:
    store = DatasetStore(tmp_path)
    first = store.promote(valid_candidate("dataset-a"))

    with pytest.raises(ValidationError) as caught:
        store.promote(candidate_with_gap("dataset-b"))

    assert caught.value.code is DataFailureCode.MISSING_BAR
    assert store.resolve("latest").manifest.dataset_id == first.manifest.dataset_id


def test_dataset_id_depends_only_on_normalized_partition_hashes() -> None:
    left = build_manifest(retrieved_at=datetime(2026, 7, 15, tzinfo=UTC))
    right = build_manifest(retrieved_at=datetime(2026, 7, 16, tzinfo=UTC))
    assert left.dataset_id == right.dataset_id
```

- [x] **Step 2: Run the focused tests and confirm RED**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_history_data.py -q
```

Expected: imports fail for missing `history_data` contracts.

- [x] **Step 3: Implement canonical rows, manifests, and validation**

Use these public shapes:

```python
@dataclass(frozen=True, slots=True)
class PartitionManifest:
    path: str
    symbol: str
    interval: str
    first_open: datetime
    last_open: datetime
    row_count: int
    sha256: str
    gap_count: int
    duplicate_count: int
    conflict_count: int
    invalid_row_count: int


@dataclass(frozen=True, slots=True)
class DatasetManifest:
    schema_version: str
    dataset_id: str
    source: str
    retrieved_at: datetime
    cutoff: datetime
    partitions: tuple[PartitionManifest, ...]


@dataclass(frozen=True, slots=True)
class HistoricalDataset:
    root: Path
    manifest: DatasetManifest
```

Canonical JSONL rows contain `timestamp`, `symbol`, `exchange`, `interval`, `open`, `high`, `low`, `close`, `volume`, and `bid_ask_spread`; decimal fields serialize as plain strings and UTC timestamps as `YYYY-MM-DDTHH:MM:SS+00:00`. Sort by `(symbol, timestamp)` before hashing.

The dataset ID is SHA-256 of canonical JSON containing only schema version, source name, cutoff, and sorted `(partition path, partition hash)` pairs. Retrieval time remains provenance but does not perturb content identity.

- [x] **Step 4: Implement atomic store semantics**

`DatasetStore(root)` must expose:

```python
def resolve(self, reference: str) -> HistoricalDataset:
    """Resolve an immutable dataset ID or the atomically pinned latest ID."""

def promote(self, candidate: DatasetCandidate) -> HistoricalDataset:
    """Validate staging content, rename it atomically, then replace latest.json."""
```

Write under `.staging-` followed by `uuid4().hex`, fsync each partition and manifest, validate hashes from disk, rename staging to the computed dataset ID, then atomically replace `latest.json` using a same-directory temporary file. Never modify an existing dataset directory. Failed staging directories may be cleaned, but the previous `latest.json` must remain byte-for-byte unchanged.

- [x] **Step 5: Run focused and property tests**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_history_data.py -q
.venv/bin/python -m pytest tests/test_advisor_validation_contracts.py tests/test_advisor_validation_isolation.py -q
```

Expected: all tests pass.

- [x] **Step 6: Commit Task 3**

```bash
git add crypto_quant/advisor_validation/history_data.py tests/test_advisor_validation_history_data.py tests/fixtures/advisor_validation/history
git commit -m "feat: add immutable advisor validation datasets"
```

---

## Task 4: Acquire Official Public Binance 1h History with a Bounded Fetcher

**Files:**

- Modify: `crypto_quant/advisor_validation/history_data.py`
- Create: `tests/test_advisor_validation_history_fetch.py`

- [x] **Step 1: Write failing pagination, cutoff, retry, and interruption tests**

Use an injected fake JSON client. Assert:

- requests use only `https://data-api.binance.vision/api/v3/klines`;
- Binance symbols are exactly `BTCUSDT` and `ETHUSDT`;
- `interval=1h`, `limit=1000`, and the next page starts exactly one hour after the last returned open;
- the latest cutoff is the start of the current Asia/Shanghai day converted to UTC;
- bars whose close is after the cutoff are discarded;
- retry count is bounded and retry delays are injected in tests;
- an interrupted/failed fetch never promotes the partial dataset.

```python
@pytest.mark.asyncio
async def test_fetcher_excludes_incomplete_latest_day(tmp_path: Path) -> None:
    now = datetime(2026, 7, 15, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    source = FakeHistoricalSource(rows_around(now))
    dataset = await HistoricalDatasetFetcher(source, DatasetStore(tmp_path)).fetch(
        start=date(2019, 1, 1),
        end="latest",
        now=now,
    )
    assert dataset.manifest.cutoff == datetime(2026, 7, 14, 16, 0, tzinfo=UTC)
    assert all(
        part.last_open + timedelta(hours=1) <= dataset.manifest.cutoff
        for part in dataset.manifest.partitions
    )
```

- [x] **Step 2: Run the focused tests and confirm RED**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_history_fetch.py -q
```

Expected: failures for missing historical source and fetcher.

- [x] **Step 3: Implement the public historical source**

Add `BinanceHistoricalKlineSource` backed by `crypto_quant.data.rest.HttpJsonClient`. Build query strings with `urllib.parse.urlencode`, parse Binance array indices 0-5 into `KlineData`, normalize open timestamps to aware UTC, and set `exchange="BINANCE_DATA"`.

```python
class BinanceHistoricalKlineSource:
    BASE_URL = "https://data-api.binance.vision"

    async def fetch_page(
        self,
        *,
        symbol: str,
        start_ms: int,
        end_ms: int,
        limit: int = 1000,
    ) -> tuple[KlineData, ...]:
        query = urlencode(
            {
                "symbol": symbol.replace("/", ""),
                "interval": "1h",
                "startTime": start_ms,
                "endTime": end_ms,
                "limit": limit,
            }
        )
        payload = await self.client.get_json(f"{self.BASE_URL}/api/v3/klines?{query}")
        return parse_public_klines(payload, symbol=symbol)
```

Catch transport/parser exceptions only at the boundary and raise `ValidationError(DataFailureCode.DOWNLOAD_FAILED, {"symbol": symbol, "page": page_number})` without preserving the URL or exception text in public output.

- [x] **Step 4: Implement bounded acquisition and yearly partitioning**

`HistoricalDatasetFetcher.fetch(start, end, now)` must fetch both symbols in stable order, validate every page, deduplicate identical boundary rows, reject conflicting duplicates, split rows by UTC open year, and call `DatasetStore.promote` only after both full symbol ranges pass validation. Use exactly three attempts per page with injected delays `(0, 1, 2)` seconds in production and `(0, 0, 0)` in tests.

- [x] **Step 5: Run acquisition regressions**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_history_fetch.py tests/test_advisor_validation_history_data.py -q
```

Expected: all tests pass; no network call occurs in tests.

- [x] **Step 6: Commit Task 4**

```bash
git add crypto_quant/advisor_validation/history_data.py tests/test_advisor_validation_history_fetch.py
git commit -m "feat: fetch public Binance validation history"
```

---

## Task 5: Implement Completed-Bar Aggregation, Schedules, Windows, and Lookahead Guards

**Files:**

- Create: `crypto_quant/advisor_validation/aggregation.py`
- Create: `tests/test_advisor_validation_aggregation.py`
- Create: `tests/test_advisor_validation_causality.py`

- [ ] **Step 1: Write failing aggregation boundary tests**

Assert that `KlineData.timestamp` is the candle open, a 1h candle is visible only when `timestamp + 1h <= decision_at`, 4h buckets use UTC hours divisible by four, 1d buckets use UTC midnight, and OHLCV aggregation selects first open, maximum high, minimum low, last close, and summed volume.

Also assert the Shanghai decision sequence maps to UTC `16:00, 20:00, 00:00, 04:00, 08:00, 12:00`, and daily NAV sampling at 08:00 Shanghai maps to 00:00 UTC.

- [ ] **Step 2: Write the failing future-access sentinel**

```python
def test_historical_view_raises_if_strategy_requests_future_bar() -> None:
    decision_at = datetime(2025, 1, 1, 4, tzinfo=UTC)
    view = HistoricalView(indexed_fixture(), visible_through=decision_at)

    with pytest.raises(ValidationError) as caught:
        view.bar_at("BTC/USDT", decision_at + timedelta(hours=1))

    assert caught.value.code is DataFailureCode.FUTURE_ACCESS
```

Add a sentinel bar with an impossible future close and prove advice at `T` is unchanged whether the sentinel exists or not.

- [ ] **Step 3: Run the focused tests and confirm RED**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_aggregation.py tests/test_advisor_validation_causality.py -q
```

Expected: imports fail for missing aggregation/view APIs.

- [ ] **Step 4: Implement aggregation and visible history**

Expose:

```python
def aggregate_completed(
    bars_1h: Sequence[KlineData],
    *,
    interval: Literal["4h", "1d"],
    visible_through: datetime,
) -> tuple[KlineData, ...]:
    """Aggregate only complete UTC-aligned buckets closed by visible_through."""


class HistoricalView:
    def completed_series(
        self,
        symbol: str,
        interval: Literal["1h", "4h", "1d"],
        decision_at: datetime,
    ) -> tuple[KlineData, ...]:
        """Return no candle whose close is later than decision_at."""

    def eligible_fill_bar(self, symbol: str, decision_at: datetime) -> KlineData | None:
        """Return the 1h bar opening exactly at decision_at + one hour."""
```

Require every derived 4h bucket to contain four consecutive 1h bars and every derived 1d bucket to contain 24. Incomplete buckets are omitted, never padded.

- [ ] **Step 5: Implement calendar half-year windows and warm-up eligibility**

Create `calendar_half_years(start, cutoff)` that returns `[Jan 1, Jul 1)` and `[Jul 1, Jan 1)` UTC boundaries corresponding to Asia/Shanghai calendar labels. A window is eligible only if all required warm-up bars exist before its first decision and every scored 1h bar through the window end exists. Return explicit `WindowEligibility(label, start, end, eligible, reason_code)` for ineligible windows.

- [ ] **Step 6: Run aggregation and causality tests**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_aggregation.py tests/test_advisor_validation_causality.py -q
```

Expected: all tests pass.

- [ ] **Step 7: Commit Task 5**

```bash
git add crypto_quant/advisor_validation/aggregation.py tests/test_advisor_validation_aggregation.py tests/test_advisor_validation_causality.py
git commit -m "feat: add causal advisor history views"
```

---

## Task 6: Build the Decimal Research Portfolio and Delayed Fill Simulator

**Files:**

- Create: `crypto_quant/advisor_validation/simulation.py`
- Create: `tests/test_advisor_validation_simulation.py`

- [ ] **Step 1: Write failing fill and accounting tests**

Cover:

- 100,000 USDT initial NAV and zero crypto;
- fills only at the open of the bar beginning `T + 1h`;
- adverse buy/sell slippage and fee-on-notional under each cost scenario;
- sells before buys;
- deterministic alphabetical symbol order;
- proportional buy reduction when cash cannot cover target plus costs;
- no negative cash, leverage, shorts, per-symbol target above 35%, or total target above 60%;
- skipped fill when the exact next-hour bar is missing;
- advice run ID, decision time, eligible fill time, target, fill price, fee, slippage cost, and reason code retained on each fill;
- attempted, blocked, and actually executed risk-increase counters under degraded quality or active breakers.
- weighted-average cost basis and realized PnL on sells, so the shared 72-hour loss cooldown receives deterministic simulated outcomes.
- decision-time risk snapshots: maximum drawdown from all prior decision marks and daily drawdown from the first decision mark of the current Asia/Shanghai date.

```python
def test_buy_uses_next_hour_open_with_adverse_costs() -> None:
    portfolio = ResearchPortfolio.initial()
    result = portfolio.rebalance(
        decision=allocation_decision("run-1", target_btc="0.30"),
        fill_bars={"BTC/USDT": bar(open="100", timestamp="2025-01-01T05:00:00Z")},
        scenario=BASE_COST,
    )
    fill = result.fills[0]
    assert fill.eligible_fill_time.isoformat() == "2025-01-01T05:00:00+00:00"
    assert fill.fill_price == Decimal("100.0500")
    assert fill.fee > 0
    assert result.state.cash >= 0
```

- [ ] **Step 2: Run the focused tests and confirm RED**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_simulation.py -q
```

Expected: missing `simulation` module/API failures.

- [ ] **Step 3: Implement immutable ledger records and portfolio state**

Define:

```python
@dataclass(frozen=True, slots=True)
class SimulatedFill:
    advice_run_id: str
    symbol: str
    side: Literal["buy", "sell"]
    decision_time: datetime
    eligible_fill_time: datetime
    target_pct: Decimal
    quantity: Decimal
    reference_price: Decimal
    fill_price: Decimal
    executed_notional: Decimal
    fee: Decimal
    slippage_cost: Decimal
    reason_code: str


@dataclass(frozen=True, slots=True)
class PortfolioState:
    cash: Decimal
    quantities: Mapping[str, Decimal]
    last_prices: Mapping[str, Decimal]
    average_costs: Mapping[str, Decimal]


class ResearchPortfolio:
    @classmethod
    def initial(cls) -> "ResearchPortfolio":
        return cls(PortfolioState(STARTING_NAV, zero_quantities(), {}, zero_costs()))
```

`rebalance` computes current NAV at eligible open prices, clips structurally invalid targets to hard limits while recording a validation failure, executes all sells, then funds buys. If cash is short, multiply all buy notionals by one deterministic factor that includes fees; do not favor BTC or ETH.

- [ ] **Step 4: Implement NAV, drawdown, turnover, and audit counters**

Mark the portfolio at every decision `T` using the latest completed 1h closes visible at `T`. Maintain a decision-time risk path: maximum drawdown uses the running peak of all decision marks, and daily drawdown uses the first decision mark on the current Asia/Shanghai calendar date. Feed those values into `DecisionPortfolioState`. Separately record `NavPoint(timestamp, nav, cash, allocations, drawdown_pct, market_states)` at 08:00 Asia/Shanghai for performance metrics.

Turnover is total absolute executed notional divided by contemporaneous NAV. Separate fee and slippage costs. Buys update weighted-average cost with adverse fill price and fees; sells append timestamped realized PnL equal to net proceeds minus released average cost. Count advice evaluations, allocation changes, skipped fills, attempted degraded-state increases, blocked degraded-state increases, and any unsafe increase that actually reaches a fill. The safety gate is based on the last count being zero; successfully blocked attempts are evidence that the veto worked and must not fail the gate.

- [ ] **Step 5: Run simulator and causality regressions**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_simulation.py tests/test_advisor_validation_causality.py -q
```

Expected: all tests pass.

- [ ] **Step 6: Commit Task 6**

```bash
git add crypto_quant/advisor_validation/simulation.py tests/test_advisor_validation_simulation.py
git commit -m "feat: simulate delayed advisor allocations"
```

---

## Task 7: Add Benchmarks, Metrics, Attribution, and Verdict Gates

**Files:**

- Create: `crypto_quant/advisor_validation/benchmarks.py`
- Create: `crypto_quant/advisor_validation/analytics.py`
- Create: `tests/test_advisor_validation_benchmarks.py`
- Create: `tests/test_advisor_validation_analytics.py`

- [ ] **Step 1: Write failing benchmark schedule tests**

Assert the same start NAV, valuation timestamps, delayed fills, and selected cost scenario are used for:

- 100% BTC hold;
- 100% ETH hold;
- 50/50 BTC/ETH hold;
- DCA with 40% permanent cash and 60% risk budget split equally, using 12 monthly tranches continuously or six in a half-year window, with no external cash;
- risk-matched 30% BTC / 30% ETH / 40% USDT rebalanced at the first eligible decision of each calendar quarter.

Raw market references may exceed 60%; only benchmark code may set those targets. The risk-matched comparator must never exceed 60%.

- [ ] **Step 2: Write failing metric and gate truth-table tests**

Use hand-calculated NAV series for total return, annualized return, 365-day volatility, max drawdown, recovery duration, zero-risk-free Sharpe, Calmar, turnover, costs, and state attribution. Assert zero variance and zero drawdown produce `None` ratios rather than zero or infinity.

```python
@pytest.mark.parametrize(
    ("base_dd", "stress_return", "strategy_sharpe", "benchmark_sharpe", "positive_ratio", "unsafe_increases", "eligible", "expected"),
    [
        ("0.10", "0.01", "1.2", "1.2", "0.60", 0, 8, ValidationVerdict.PASS),
        ("0.1001", "0.01", "1.2", "1.2", "0.60", 0, 8, ValidationVerdict.FAIL),
        ("0.10", "0", "1.2", "1.2", "0.60", 0, 8, ValidationVerdict.FAIL),
        ("0.10", "0.01", None, "1.2", "0.60", 0, 8, ValidationVerdict.FAIL),
        ("0.10", "0.01", "1.2", "1.2", "0.5999", 0, 8, ValidationVerdict.FAIL),
        ("0.10", "0.01", "1.2", "1.2", "0.60", 1, 8, ValidationVerdict.FAIL),
        ("0.10", "0.01", "1.2", "1.2", "0.60", 0, 7, ValidationVerdict.FAIL),
    ],
)
def test_mandatory_gate_truth_table(
    base_dd: str,
    stress_return: str,
    strategy_sharpe: str | None,
    benchmark_sharpe: str,
    positive_ratio: str,
    unsafe_increases: int,
    eligible: int,
    expected: ValidationVerdict,
) -> None:
    assert evaluate_gates(build_gate_inputs(
        base_dd, stress_return, strategy_sharpe, benchmark_sharpe,
        positive_ratio, unsafe_increases, eligible,
    )).verdict is expected
```

- [ ] **Step 3: Run benchmark/analytics tests and confirm RED**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_benchmarks.py tests/test_advisor_validation_analytics.py -q
```

Expected: missing modules and APIs.

- [ ] **Step 4: Implement benchmark allocation schedules**

All benchmark functions return the same `AllocationDecision` used by `ResearchPortfolio`; they must not have a separate fill engine. Schedule monthly DCA tranches from the first eligible decision and quarterly rebalances from the first eligible decision in Jan/Apr/Jul/Oct.

- [ ] **Step 5: Implement metrics and attribution**

Expose:

```python
@dataclass(frozen=True, slots=True)
class PerformanceMetrics:
    total_return: Decimal
    annualized_return: Decimal | None
    annualized_volatility: Decimal | None
    max_drawdown: Decimal
    recovery_days: int | None
    sharpe: Decimal | None
    calmar: Decimal | None
    turnover: Decimal
    executed_notional: Decimal
    fee_cost: Decimal
    slippage_cost: Decimal


def compute_metrics(daily_nav: Sequence[NavPoint], fills: Sequence[SimulatedFill]) -> PerformanceMetrics:
    """Compute 365-day metrics; undefined ratios remain None."""
```

Sample daily NAV at exactly 08:00 Asia/Shanghai. Attribute time and return contribution by the existing `MarketState.value`; never invent new optimized regimes.

- [ ] **Step 6: Implement the verdict contract**

`evaluate_gates` returns six named `GateResult` entries and an overall verdict. Any dataset-integrity or causality failure bypasses performance gates and returns `INVALID_DATA`. Otherwise PASS requires all six gates exactly as approved. Evidence contains normalized metric names, values, window labels, and count fields.

- [ ] **Step 7: Run all focused analytics tests**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_benchmarks.py tests/test_advisor_validation_analytics.py tests/test_advisor_validation_simulation.py -q
```

Expected: all tests pass.

- [ ] **Step 8: Commit Task 7**

```bash
git add crypto_quant/advisor_validation/benchmarks.py crypto_quant/advisor_validation/analytics.py tests/test_advisor_validation_benchmarks.py tests/test_advisor_validation_analytics.py
git commit -m "feat: score advisor validation gates"
```

---

## Task 8: Orchestrate Continuous, Cost, Benchmark, and Half-Year Replays

**Files:**

- Create: `crypto_quant/advisor_validation/replay.py`
- Create: `tests/test_advisor_validation_replay.py`
- Create: `tests/fixtures/advisor_validation/replay/fixture-manifest.json`
- Create: `tests/fixtures/advisor_validation/replay/BTCUSDT-1h.jsonl`
- Create: `tests/fixtures/advisor_validation/replay/ETHUSDT-1h.jsonl`

- [ ] **Step 1: Write a failing deterministic offline end-to-end replay test**

The compact fixture must contain enough pre-window warm-up for configured 1h/4h/1d lookbacks, two complete scored half-year windows, known decision timestamps, and at least one allocation change. Assert the entire normalized result object, not only the verdict.

```python
def test_replay_is_deterministic_and_uses_shared_decision_core() -> None:
    first = ValidationReplay(frozen_config(), fixture_dataset()).run()
    second = ValidationReplay(frozen_config(), fixture_dataset()).run()

    assert first.to_canonical_json() == second.to_canonical_json()
    assert first.rule_version == "advisor-v1.1"
    assert first.dataset_id == fixture_dataset().manifest.dataset_id
    assert first.scenarios.keys() == {"base", "stress", "extreme"}
    assert first.continuous["base"].advice_count > 0
    assert first.continuous["base"].fills[0].eligible_fill_time == (
        first.continuous["base"].fills[0].decision_time + timedelta(hours=1)
    )
```

Monkeypatch `AdvisorDecisionCore.generate` with a spy and assert replay calls it. Add an AST check that `replay.py` does not instantiate `SignalFusionEngine` or `RiskPolicy` directly.

- [ ] **Step 2: Run the replay test and confirm RED**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_replay.py -q
```

Expected: missing replay orchestrator.

- [ ] **Step 3: Implement one causal scenario replay**

At each scheduled decision `T`:

1. expose only bars closing by `T`;
2. validate 1h/4h/1d series with the existing `MarketDataValidator` using `now=T`;
3. call the existing `MarketStateEngine`;
4. mark allocations and decision-time drawdowns using only prices visible at `T`;
5. build `DecisionPortfolioState` from the research portfolio with `valuation_only_ratio=0` and `valuation_available=True`;
6. call `AdvisorDecisionCore.generate` with frozen config and only realized PnL entries inside the configured 72-hour cooldown window;
7. record advice before requesting any fill bar;
8. request only the exact `T + 1h` open and rebalance;
9. value the portfolio on the approved daily schedule.

The continuous replay begins at the first scheduled decision where all configured 1h, 4h, and 1d lookbacks are complete and GOOD. Earlier decisions are warm-up exclusions, not invalid data. A complete half-year window is eligible only when its own first scheduled decision has the required prior warm-up.

Use deterministic run IDs derived from dataset ID, scenario, window label, rule version, and config hash. Do not use wall-clock time in result identity.

- [ ] **Step 4: Expand orchestration across all approved evaluations**

`ValidationReplay.run()` must produce:

- continuous advisor results for base, stress, and extreme costs;
- raw, DCA, and risk-matched benchmarks independently under base, stress, and extreme costs; the base risk-matched Sharpe is the hard-gate comparator;
- every calendar half-year's eligibility plus independent base-cost replay from 100,000 USDT and zero crypto;
- metrics, attribution, audit counters, gate results, and overall verdict;
- explicit skipped-fill and invalid-data evidence.

Do not reuse a portfolio, fill, NAV series, or benchmark execution between cost scenarios or windows.

- [ ] **Step 5: Add invalid-data propagation tests**

Parametrize missing bar, hash mismatch, future-access sentinel, malformed OHLCV, and incomplete scored window. Integrity/causality faults must return `INVALID_DATA`; ordinary ineligible edge windows are reported and excluded without invalidating a valid continuous dataset.

- [ ] **Step 6: Run replay plus all lower-layer regressions**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_replay.py tests/test_advisor_validation_causality.py tests/test_advisor_validation_simulation.py tests/test_advisor_validation_analytics.py -q
```

Expected: all tests pass and two identical fixture runs produce byte-identical canonical results.

- [ ] **Step 7: Commit Task 8**

```bash
git add crypto_quant/advisor_validation/replay.py tests/test_advisor_validation_replay.py tests/fixtures/advisor_validation/replay
git commit -m "feat: replay frozen advisor rules historically"
```

---

## Task 9: Add Deterministic Reports and the Isolated Read-Only CLI

**Files:**

- Create: `crypto_quant/advisor_validation/report.py`
- Create: `crypto_quant/advisor_validation/runner.py`
- Create: `tests/test_advisor_validation_report.py`
- Modify: `main_agent.py`
- Modify: `tests/test_advisor_cli.py`
- Modify: `README.md`

- [ ] **Step 1: Write failing report contract tests**

Assert JSON contains schema version, run ID, dataset ID and hashes, Git commit, Python version, rule version, config hash, costs/fill assumptions, continuous/windows/regimes/benchmarks, all six gates, verdict, and limitations. Assert decimals are strings, undefined ratios are `null`, keys are stable, and Markdown contains evidence but no instruction to buy/sell.

Also assert report exceptions expose stable codes only and redact strings matching `sendkey`, `token`, `secret`, `api_key`, `http://`, and `https://`.

- [ ] **Step 2: Write failing CLI isolation tests**

```python
def test_validate_show_does_not_construct_live_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        main_agent,
        "InvestmentAdvisorAgent",
        lambda *args, **kwargs: pytest.fail("live agent must not be constructed"),
    )
    result = asyncio.run(main_agent.main_async([
        "--state-dir", str(fixture_state_dir()), "validate", "show", "latest"
    ]))
    assert result["verdict"] in {"PASS", "FAIL", "INVALID_DATA"}
```

Test these parses exactly:

```text
validate fetch --from 2019-01-01 --to latest
validate run --dataset latest
validate show latest
```

For `show`, patch network clients and replay constructors to fail if called. For all validation commands, create sentinel live portfolio/NAV/alert/audit files and assert hashes and mtimes remain unchanged.

- [ ] **Step 3: Run report/CLI tests and confirm RED**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_report.py tests/test_advisor_cli.py -q
```

Expected: parser rejects `validate` and report APIs are missing.

- [ ] **Step 4: Implement canonical JSON and Markdown report writers**

`ValidationReportWriter` writes:

```text
state/advisor-validation/runs/{validation_run_id}.json
state/advisor-validation/runs/{validation_run_id}.md
```

Write both through same-directory temporary files and atomically replace final artifacts only after serialization succeeds. Update `runs/latest.json` last. `show latest` resolves only this local index and reads the existing JSON; it does not access datasets, network, config secrets, or replay code.

Limitations must state: historical results do not guarantee future performance; validation is BTC/ETH only; public Binance data is used; costs are modeled; no parameter optimization occurred; output is research evidence and not an execution instruction.

- [ ] **Step 5: Add CLI parsers and dispatch validation before live-agent construction**

Change `main_async` to accept an optional argv for tests, load only the public config/state root, and dispatch validation before constructing `InvestmentAdvisorAgent`:

```python
async def main_async(argv: Sequence[str] | None = None) -> dict[str, Any]:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = load_agent_config(args.config)
    state_dir = Path(args.state_dir)

    if args.command == "validate":
        return await run_validate(args, config=config, state_dir=state_dir)

    agent = InvestmentAdvisorAgent(config, state_dir=state_dir)
```

`run_validate` maps:

- `fetch` to `HistoricalDatasetFetcher` and prints dataset ID/cutoff/partition counts;
- `run` to immutable dataset resolution, replay, report writing, and the completed run ID/verdict;
- `show` to report-store read only.

Exit behavior: successful fetch/show returns zero; completed PASS or FAIL validation is a successful command with verdict in JSON; `INVALID_DATA` and operational errors return a non-zero process exit while still writing/printing the safe error contract.

- [ ] **Step 6: Document only the approved commands and boundary**

Add a README section with the three exact commands, cache/run paths, `advisor-v1.1` freeze, public-data statement, read-only/no-orders guarantee, expected data volume warning, and PASS/FAIL/INVALID_DATA interpretation. Do not document launchd activation or SendKey setup as part of validation.

- [ ] **Step 7: Run CLI, report, and isolation regressions**

```bash
.venv/bin/python -m pytest tests/test_advisor_validation_report.py tests/test_advisor_cli.py tests/test_advisor_validation_isolation.py -q
```

Expected: all tests pass, `validate show latest` performs zero network calls, and sentinel live-state files are unchanged.

- [ ] **Step 8: Commit Task 9**

```bash
git add crypto_quant/advisor_validation/report.py crypto_quant/advisor_validation/runner.py main_agent.py tests/test_advisor_validation_report.py tests/test_advisor_cli.py README.md
git commit -m "feat: expose read-only advisor validation CLI"
```

---

## Task 10: Complete Full Verification and the Formal 2019-to-Latest Acceptance Run

**Files:**

- Modify only if verification finds an in-scope defect: files introduced or modified in Tasks 1-9 and their tests
- Runtime artifacts only, ignored by Git: `state/advisor-validation/datasets/`, `state/advisor-validation/runs/`

- [ ] **Step 1: Run formatting, static checks, and the full offline suite**

```bash
.venv/bin/python -m ruff check crypto_quant/advisor/decision_core.py crypto_quant/advisor_validation main_agent.py tests/test_advisor_decision_core.py tests/test_advisor_validation_*.py tests/test_advisor_cli.py
.venv/bin/python -m mypy crypto_quant/advisor/decision_core.py crypto_quant/advisor_validation main_agent.py
.venv/bin/python -m pytest -q
```

Expected: every command exits zero. Record the exact test count in the final handoff. If a test fails, add the smallest reproducing regression test before changing implementation, then rerun the focused slice and all three commands.

- [ ] **Step 2: Prove the read-only package boundary mechanically**

```bash
rg -n "crypto_quant\.(execution|oms)|advisor_portfolio\.json|advisor_nav_history\.json|advisor-alert-state\.json|advisor-notifications\.jsonl|sendkey|webhook|api_key|secret|token" crypto_quant/advisor_validation
```

Expected: no matches except explicit redaction/forbidden-string test constants outside the production package. Re-run `tests/test_advisor_validation_isolation.py` after inspection.

- [ ] **Step 3: Snapshot protected state before the formal run**

Record SHA-256 and mtimes, when present, for:

```text
state/advisor_portfolio.json
state/advisor_nav_history.json
state/advisor-alert-state.json
state/advisor-notifications.jsonl
```

Also record `launchctl print gui/$(id -u)/com.xuchenglang.crypto-advisor` status without loading or changing it.

- [ ] **Step 4: Fetch and validate the complete approved public dataset**

This is the only network-dependent acceptance step and is not part of CI:

```bash
.venv/bin/python main_agent.py validate fetch --from 2019-01-01 --to latest
```

Expected: a promoted immutable dataset under `state/advisor-validation/datasets/{dataset_id}/`, complete BTC/ETH yearly partitions, zero scored-period gaps/duplicates/conflicts/invalid rows, and an atomic `latest.json` pointing to that dataset ID. If public acquisition fails, preserve the previous valid `latest`; do not weaken integrity checks or interpolate missing bars.

- [ ] **Step 5: Run the formal validation and show the completed artifact**

```bash
.venv/bin/python main_agent.py validate run --dataset latest
.venv/bin/python main_agent.py validate show latest
```

Expected: deterministic JSON and Markdown artifacts with PASS, FAIL, or INVALID_DATA; all scenarios, benchmarks, eligible/ineligible windows, attribution, costs, audit counts, six gate results, and limitations present. PASS/FAIL is an evidence outcome, not a reason to alter rules automatically. `INVALID_DATA` means Task 10 is not complete until the integrity/causality defect is corrected and the run is repeated.

- [ ] **Step 6: Repeat the run and verify determinism**

Run `validate run --dataset latest` a second time after confirming `latest.json` is unchanged. Ignore provenance fields explicitly defined as runtime metadata; canonical analytical payloads, run identity, metrics, gates, and report body hashes must match exactly.

- [ ] **Step 7: Verify protected state and launchd are unchanged**

Compare the protected-file hashes/mtimes and launchd status with Step 3. Expected: exact matches and no loaded/restored service. Run:

```bash
git status --short
git diff --check
```

Expected: only intended source/test/doc changes are tracked; dataset/run artifacts remain ignored.

- [ ] **Step 8: Commit any verification-only fixes, then perform the single final review**

If no fix was required, do not create an empty commit. If fixes were required:

```bash
git add crypto_quant/advisor/decision_core.py crypto_quant/advisor/agent.py crypto_quant/advisor_validation main_agent.py README.md tests/test_advisor_decision_core.py tests/test_advisor_orchestration.py tests/test_advisor_validation_contracts.py tests/test_advisor_validation_isolation.py tests/test_advisor_validation_history_data.py tests/test_advisor_validation_history_fetch.py tests/test_advisor_validation_aggregation.py tests/test_advisor_validation_causality.py tests/test_advisor_validation_simulation.py tests/test_advisor_validation_benchmarks.py tests/test_advisor_validation_analytics.py tests/test_advisor_validation_replay.py tests/test_advisor_validation_report.py tests/test_advisor_cli.py tests/fixtures/advisor_validation
git commit -m "fix: close advisor validation acceptance gaps"
```

Perform the sole code/spec review now, covering: approved-spec coverage, future-data exclusion, exact fill delay, live/core parity, cost isolation, gate truth table, stable errors, protected-state immutability, and absence of forbidden imports. Resolve every P0/P1/P2 finding with a red regression test and rerun Steps 1, 5, 6, and 7.

- [ ] **Step 9: Prepare the final handoff without merging or pushing**

Report:

- branch and local commit IDs;
- dataset ID/cutoff/hash summary;
- full-suite test count and static-check status;
- final verdict and each gate result;
- eligible/ineligible window counts;
- protected-state and launchd unchanged evidence;
- exact JSON/Markdown artifact paths;
- whether any final-review findings remain.

Stop on the isolated branch. Do not merge to `main`, push GitHub, restore launchd, configure SendKey, or initialize real holdings without a new explicit user instruction.

---

## Specification Coverage Checklist

- [ ] 2019-01-01 through latest complete Asia/Shanghai day is enforced at acquisition and reported.
- [ ] Only BTC/USDT, ETH/USDT, and USDT cash participate; valuation-only assets are excluded.
- [ ] Live and replay paths share one deterministic decision/clamp implementation with parity tests.
- [ ] Dataset content is immutable, hashed, validated, atomically promoted, and pinned per run.
- [ ] 4h/1d candles and six daily decisions use completed bars only.
- [ ] Advice is recorded at `T`; fills use only the open at `T + 1h`.
- [ ] Continuous and independent calendar half-year runs use frozen configuration and fresh normalized portfolios.
- [ ] 35% per-symbol, 60% combined, no leverage/short/negative-cash constraints hold.
- [ ] Base/stress/extreme costs are independently simulated.
- [ ] Five approved benchmarks use the same data, timing, and cost machinery.
- [ ] All metrics, attribution, audit counts, six gates, and undefined-ratio semantics are tested.
- [ ] `INVALID_DATA` has precedence over PASS/FAIL on integrity or causality failures.
- [ ] JSON/Markdown reports and `validate fetch/run/show` obey the read-only boundary.
- [ ] Full historical data and runtime reports remain ignored and out of CI/Git.
- [ ] Exactly one final review occurs after implementation and full verification.

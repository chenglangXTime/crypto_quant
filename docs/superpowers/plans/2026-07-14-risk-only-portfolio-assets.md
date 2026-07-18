# Risk-Only Portfolio Assets Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task-by-task. Do not dispatch subagents; the user explicitly requested inline execution with one mid-point review and one final review. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Include the user's complete crypto portfolio in deterministic valuation and risk controls while keeping BTC/USDT and ETH/USDT as the only strategy and advice symbols.

**Architecture:** Split strategy candles from point-in-time portfolio quotes. A new quote service returns timestamped, quality-classified public marks; the portfolio tracker values every whitelisted holding, while the existing market-state and signal path receives only BTC/ETH. Reports and alerts consume the combined portfolio view, but valuation-only assets never receive actions or targets.

**Tech Stack:** Python 3.11+, standard-library `asyncio`, `dataclasses`, `Decimal`, `zoneinfo`, JSON state, Binance public REST, CoinGecko public REST, pytest, Ruff, Mypy, macOS launchd.

## Global Constraints

- Work only in `/private/tmp/BIBI-codex-alt-risk` on branch `codex/alt-risk-portfolio` until final integration.
- Python support remains `>=3.11`; retain `slots=True` on dataclasses.
- Strategy symbols are exactly `BTC/USDT` and `ETH/USDT`.
- Valuation-only symbols are HYPE, AAVE, SUI, SOL, ORDI, FET, and TRUMP against USDT.
- Public market data and manual holdings only; no private API, signing, orders, withdrawals, leverage, or automated trading.
- External news, social, and macro sources remain disabled.
- Daily brief remains 08:00 Asia/Shanghai; event checks remain every four hours with 08:00 omitted.
- Maximum BTC or ETH position is 35%; maximum total non-USDT exposure is 60%.
- Maximum Asia/Shanghai-calendar-day drawdown is 5%; maximum operational drawdown is 10%.
- Public quotes older than 30 minutes are stale; two-source deviation above 2% is conflicted.
- Any non-zero holding without a usable quote makes portfolio valuation unavailable, skips the NAV snapshot, and prohibits increased BTC/ETH exposure.
- Corrupt state must fail closed and must never be overwritten automatically.
- State and generated reports remain ignored; no real credential or portfolio state is committed.
- Kimi's backup at `/private/tmp/BIBI-kimi-backup-20260714-7gPAKq` is reference-only and must not be cherry-picked wholesale.
- Keep launchd unloaded and crontab absent until merged-main verification and personal-state initialization succeed.

---

## File Structure

- Create `crypto_quant/advisor/valuation_quotes.py`: quote types, quality classification, and public multi-source quote orchestration.
- Modify `crypto_quant/advisor/config.py`: strict strategy/valuation separation and personal policy parsing.
- Reuse `crypto_quant/data/rest.py` without modification: its CoinGecko client already accepts a list of IDs in one request.
- Modify `config/agent.yaml`: approved asset identities, 35%/60%, 5%/10%, rule version `advisor-v1.1`, and 08:00 schedule.
- Modify `crypto_quant/advisor/portfolio_tracker.py`: configured whitelist, profile facts, optional entry date, Asia/Shanghai daily drawdown, and position breakdown.
- Modify `crypto_quant/advisor/agent.py`: one analysis time, BTC/ETH strategy batch, full-portfolio quote batch, and fail-closed valuation.
- Modify `crypto_quant/advisor/daily_brief.py`: position-level valuation reporting and portfolio-limit usage.
- Modify `crypto_quant/advisor/alerting.py`: portfolio quote-quality and limit-crossing snapshots without valuation-only action alerts.
- Modify `main_agent.py`: strict dynamic position whitelist, BTC/ETH-only checks, profile commands, and expanded JSON portfolio output.
- Modify `README.md`: risk-only semantics, personal setup commands, and launchd recovery procedure.
- Create `tests/test_advisor_valuation_quotes.py`: quote-quality unit tests.
- Modify `tests/test_advisor_config.py`, `tests/test_advisor_portfolio.py`, `tests/test_advisor_orchestration.py`, `tests/test_advisor_cli.py`, `tests/test_advisor_alerting.py`, `tests/test_advisor_scheduled_runner.py`, and `tests/test_advisor_launchd.py`.

---

### Task 1: Strict Configuration and Public Valuation Quotes

**Files:**
- Create: `crypto_quant/advisor/valuation_quotes.py`
- Create: `tests/test_advisor_valuation_quotes.py`
- Modify: `crypto_quant/advisor/config.py:12-247`
- Modify: `config/agent.yaml:1-57`
- Modify: `tests/test_advisor_config.py`

**Interfaces:**
- Produces: `ValuationAssetConfig(symbol: str, coin_id: str)`.
- Produces: `ValuationConfig(assets, max_quote_age_minutes)`.
- Produces: `AgentConfig.strategy_symbols`, compatibility property `AgentConfig.symbols`, `AgentConfig.allowed_position_symbols`, and `AgentConfig.coin_id_by_symbol`.
- Produces: `QuoteQuality`, `ValuationQuote`, `ValuationQuoteBatch.usable_prices()`, and `PublicValuationQuoteService.fetch(symbols, as_of)`.
- Consumes later: Task 2 injects `PublicValuationQuoteService` into `InvestmentAdvisorAgent` and passes `allowed_position_symbols` into `PortfolioTracker`.

- [ ] **Step 1: Write failing strict-configuration tests**

Add tests that prove strategy symbols, valuation identities, caps, breakers, and schedule are distinct and exact:

```python
def test_personal_config_separates_strategy_and_valuation_assets() -> None:
    config = load_agent_config("config/agent.yaml")

    assert config.rule_version == "advisor-v1.1"
    assert config.strategy_symbols == ("BTC/USDT", "ETH/USDT")
    assert config.symbols == config.strategy_symbols
    assert config.allowed_position_symbols == frozenset(
        {
            "BTC/USDT", "ETH/USDT", "HYPE/USDT", "AAVE/USDT",
            "SUI/USDT", "SOL/USDT", "ORDI/USDT", "FET/USDT",
            "TRUMP/USDT",
        }
    )
    assert config.coin_id_by_symbol["HYPE/USDT"] == "hyperliquid"
    assert config.coin_id_by_symbol["FET/USDT"] == "fetch-ai"
    assert config.portfolio.max_position_pct == Decimal("0.35")
    assert config.portfolio.max_total_crypto_pct == Decimal("0.60")
    assert config.risk.max_daily_drawdown_pct == Decimal("0.05")
    assert config.risk.max_total_drawdown_pct == Decimal("0.10")
    assert config.schedule.daily_brief_time == "08:00"


@pytest.mark.parametrize(
    "valuation",
    [
        [{"symbol": "BTC/USDT", "coin_id": "bitcoin"}],
        [
            {"symbol": "HYPE/USDT", "coin_id": "hyperliquid"},
            {"symbol": "HYPE/USDT", "coin_id": "hyperliquid-2"},
        ],
        [
            {"symbol": "HYPE/USDT", "coin_id": "hyperliquid"},
            {"symbol": "OTHER/USDT", "coin_id": "hyperliquid"},
        ],
        [{"symbol": "HYPE/USD", "coin_id": "hyperliquid"}],
        [{"symbol": "HYPE/USDT", "coin_id": ""}],
    ],
)
def test_config_rejects_ambiguous_valuation_identity(
    tmp_path: Path,
    valuation: list[dict[str, str]],
) -> None:
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps({"valuation": {"assets": valuation}}))

    with pytest.raises(ValueError, match="valuation"):
        load_agent_config(path)
```

- [ ] **Step 2: Run the configuration tests and confirm red state**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_config.py -q
```

Expected: failures for missing `strategy_symbols`, `valuation`, personal limits, and identity validation.

- [ ] **Step 3: Implement strict configuration types and validation**

Add these types and compatibility properties in `config.py`:

```python
@dataclass(frozen=True, slots=True)
class ValuationAssetConfig:
    symbol: str
    coin_id: str


@dataclass(frozen=True, slots=True)
class ValuationConfig:
    assets: tuple[ValuationAssetConfig, ...]
    max_quote_age_minutes: int = 30


@dataclass(frozen=True, slots=True)
class AgentConfig:
    rule_version: str
    strategy_symbols: tuple[str, ...]
    intervals: tuple[str, ...]
    report_interval_hours: int
    timezone_offset: int
    portfolio: PortfolioPolicyConfig
    market_state: MarketStateConfig
    signal_fusion: SignalFusionConfig
    risk: AdvisorRiskConfig
    data_quality: DataQualityConfig
    valuation: ValuationConfig
    schedule: ScheduleConfig
    notification: NotificationConfig
    information: InformationConfig

    @property
    def symbols(self) -> tuple[str, ...]:
        return self.strategy_symbols

    @property
    def allowed_position_symbols(self) -> frozenset[str]:
        return frozenset(
            (*self.strategy_symbols, *(asset.symbol for asset in self.valuation.assets))
        )

    @property
    def coin_id_by_symbol(self) -> dict[str, str]:
        return {
            "BTC/USDT": "bitcoin",
            "ETH/USDT": "ethereum",
            **{asset.symbol: asset.coin_id for asset in self.valuation.assets},
        }
```

Parse `agent.strategy_symbols` and `valuation.assets`, then validate with exact rules:

```python
if set(config.strategy_symbols) != {"BTC/USDT", "ETH/USDT"}:
    raise ValueError("strategy_symbols must contain exactly BTC/USDT and ETH/USDT")
if "symbols" in agent:
    raise ValueError("agent.symbols is ambiguous; use agent.strategy_symbols")
valuation_symbols = [asset.symbol for asset in config.valuation.assets]
valuation_ids = [asset.coin_id for asset in config.valuation.assets]
if set(valuation_symbols) & set(config.strategy_symbols):
    raise ValueError("valuation assets must not duplicate strategy symbols")
if len(valuation_symbols) != len(set(valuation_symbols)):
    raise ValueError("valuation asset symbols must be unique")
if len(valuation_ids) != len(set(valuation_ids)):
    raise ValueError("valuation coin IDs must be unique")
if any(not symbol.endswith("/USDT") for symbol in valuation_symbols):
    raise ValueError("valuation assets must use USDT quote currency")
if any(not coin_id.strip() for coin_id in valuation_ids):
    raise ValueError("valuation coin IDs must be non-empty")
expected_valuation = {
    "HYPE/USDT": "hyperliquid",
    "AAVE/USDT": "aave",
    "SUI/USDT": "sui",
    "SOL/USDT": "solana",
    "ORDI/USDT": "ordinals",
    "FET/USDT": "fetch-ai",
    "TRUMP/USDT": "official-trump",
}
if {asset.symbol: asset.coin_id for asset in config.valuation.assets} != expected_valuation:
    raise ValueError("valuation assets must match the approved identity whitelist")
if config.valuation.max_quote_age_minutes != 30:
    raise ValueError("max_quote_age_minutes must be 30")
```

Update `config/agent.yaml` to the approved deterministic values:

```json
{
  "rule_version": "advisor-v1.1",
  "agent": {
    "strategy_symbols": ["BTC/USDT", "ETH/USDT"],
    "intervals": ["1h", "4h", "1d"],
    "report_interval_hours": 24,
    "timezone_offset": 8
  },
  "portfolio": {
    "max_position_pct": "0.35",
    "max_total_crypto_pct": "0.60"
  },
  "risk": {
    "max_daily_drawdown_pct": "0.05",
    "max_total_drawdown_pct": "0.10",
    "max_return_correlation": "0.85"
  },
  "valuation": {
    "max_quote_age_minutes": 30,
    "assets": [
      {"symbol": "HYPE/USDT", "coin_id": "hyperliquid"},
      {"symbol": "AAVE/USDT", "coin_id": "aave"},
      {"symbol": "SUI/USDT", "coin_id": "sui"},
      {"symbol": "SOL/USDT", "coin_id": "solana"},
      {"symbol": "ORDI/USDT", "coin_id": "ordinals"},
      {"symbol": "FET/USDT", "coin_id": "fetch-ai"},
      {"symbol": "TRUMP/USDT", "coin_id": "official-trump"}
    ]
  }
}
```

Keep all existing market-state, signal, data-quality, schedule, notification, and information sections unchanged, especially `08:00` and `external_sources_enabled: false`.
Update test fixture JSON from `agent.symbols` to `agent.strategy_symbols`; add one
negative test proving the legacy key is rejected instead of silently widening
the strategy universe.

- [ ] **Step 4: Re-run strict configuration tests**

Run the Step 2 command.

Expected: all `tests/test_advisor_config.py` tests pass; existing tests using `config.symbols` continue to see only BTC/ETH.

- [ ] **Step 5: Write failing quote-quality and batch-source tests**

Create `tests/test_advisor_valuation_quotes.py` with deterministic fakes and these cases:

```python
NOW = datetime(2026, 7, 14, 8, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_two_fresh_sources_within_two_percent_are_cross_checked() -> None:
    service = PublicValuationQuoteService(
        exchange=FakeExchange({"HYPE/USDT": snapshot("HYPE/USDT", "100", NOW)}),
        coingecko=FakeCoinGecko(
            {"hyperliquid": {"usd": 101, "last_updated_at": int(NOW.timestamp())}}
        ),
        coin_id_by_symbol={"HYPE/USDT": "hyperliquid"},
        max_age=timedelta(minutes=30),
        max_deviation=Decimal("0.02"),
    )

    batch = await service.fetch(("HYPE/USDT",), as_of=NOW)

    quote = batch.quotes["HYPE/USDT"]
    assert quote.quality is QuoteQuality.CROSS_CHECKED
    assert quote.price == Decimal("100")
    assert quote.sources == ("BINANCE", "COINGECKO")


@pytest.mark.asyncio
async def test_fresh_single_source_is_usable_and_auditable() -> None:
    service = PublicValuationQuoteService(
        exchange=FailingExchange(),
        coingecko=FakeCoinGecko(
            {"hyperliquid": {"usd": 100, "last_updated_at": int(NOW.timestamp())}}
        ),
        coin_id_by_symbol={"HYPE/USDT": "hyperliquid"},
        max_age=timedelta(minutes=30),
        max_deviation=Decimal("0.02"),
    )

    quote = (await service.fetch(("HYPE/USDT",), as_of=NOW)).quotes["HYPE/USDT"]

    assert quote.quality is QuoteQuality.SINGLE_SOURCE
    assert quote.usable is True
    assert quote.issue_codes == ("exchange_unavailable",)


@pytest.mark.parametrize(
    ("exchange_price", "gecko_price", "age_minutes", "expected"),
    [
        ("100", 104, 0, QuoteQuality.CONFLICTED),
        ("0", 0, 0, QuoteQuality.INVALID),
        ("NaN", None, 0, QuoteQuality.INVALID),
        (None, 100, 31, QuoteQuality.STALE),
        (None, None, 0, QuoteQuality.MISSING),
    ],
)
@pytest.mark.asyncio
async def test_unusable_quotes_fail_closed(
    exchange_price: str | None,
    gecko_price: float | None,
    age_minutes: int,
    expected: QuoteQuality,
) -> None:
    service = make_service(exchange_price, gecko_price, age_minutes)
    quote = (await service.fetch(("HYPE/USDT",), as_of=NOW)).quotes["HYPE/USDT"]

    assert quote.quality is expected
    assert quote.usable is False
    assert quote.price is None
```

Make `FakeCoinGecko` record its `simple_price(ids, "usd")` arguments and assert
that all required IDs arrive in one sorted, deduplicated call.

- [ ] **Step 6: Run quote tests and confirm red state**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_valuation_quotes.py -q
```

Expected: import failure for `valuation_quotes`.

- [ ] **Step 7: Implement quote types and deterministic classification**

Create the public contract in `valuation_quotes.py`:

```python
class QuoteQuality(str, Enum):
    CROSS_CHECKED = "cross_checked"
    SINGLE_SOURCE = "single_source"
    MISSING = "missing"
    STALE = "stale"
    INVALID = "invalid"
    CONFLICTED = "conflicted"


@dataclass(frozen=True, slots=True)
class ValuationQuote:
    symbol: str
    price: Decimal | None
    quality: QuoteQuality
    sources: tuple[str, ...]
    source_timestamp: datetime | None
    retrieved_at: datetime
    issue_codes: tuple[str, ...] = ()

    @property
    def usable(self) -> bool:
        return self.quality in {
            QuoteQuality.CROSS_CHECKED,
            QuoteQuality.SINGLE_SOURCE,
        }


@dataclass(frozen=True, slots=True)
class ValuationQuoteBatch:
    as_of: datetime
    quotes: dict[str, ValuationQuote]

    def usable_prices(self) -> dict[str, Decimal]:
        return {
            symbol: quote.price
            for symbol, quote in self.quotes.items()
            if quote.usable and quote.price is not None
        }


class ExchangeQuoteSource(Protocol):
    async def snapshot(self, symbol: str) -> MarketSnapshot:
        raise NotImplementedError


class ReferencePriceSource(Protocol):
    async def simple_price(
        self,
        ids: list[str],
        vs_currency: str = "usd",
    ) -> dict[str, dict[str, Any]]:
        raise NotImplementedError


class PublicValuationQuoteService:
    def __init__(
        self,
        *,
        exchange: ExchangeQuoteSource,
        coingecko: ReferencePriceSource,
        coin_id_by_symbol: dict[str, str],
        max_age: timedelta,
        max_deviation: Decimal,
    ) -> None:
        self.exchange = exchange
        self.coingecko = coingecko
        self.coin_id_by_symbol = dict(coin_id_by_symbol)
        self.max_age = max_age
        self.max_deviation = max_deviation

    async def fetch(
        self,
        symbols: tuple[str, ...],
        *,
        as_of: datetime,
    ) -> ValuationQuoteBatch:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        ordered = tuple(sorted(set(symbols)))
        exchange_rows = await asyncio.gather(
            *(self.exchange.snapshot(symbol) for symbol in ordered),
            return_exceptions=True,
        )
        coin_ids = sorted({self.coin_id_by_symbol[symbol] for symbol in ordered})
        try:
            references = await self.coingecko.simple_price(coin_ids, "usd")
        except Exception:
            references = {}
        quotes = {
            symbol: self._classify(
                symbol=symbol,
                exchange_result=exchange_result,
                reference_row=references.get(self.coin_id_by_symbol[symbol]),
                as_of=as_of,
            )
            for symbol, exchange_result in zip(ordered, exchange_rows, strict=True)
        }
        return ValuationQuoteBatch(as_of=as_of, quotes=quotes)

    def _candidate(
        self,
        *,
        value: object,
        source: str,
        timestamp: datetime | None,
        as_of: datetime,
    ) -> tuple[tuple[Decimal, str, datetime] | None, str | None]:
        try:
            price = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            return None, "invalid_price"
        if not price.is_finite() or price <= 0:
            return None, "invalid_price"
        if timestamp is None or timestamp.tzinfo is None or timestamp.utcoffset() is None:
            return None, "invalid_timestamp"
        normalized = timestamp.astimezone(timezone.utc)
        normalized_as_of = as_of.astimezone(timezone.utc)
        if normalized > normalized_as_of:
            return None, "future_timestamp"
        if normalized_as_of - normalized > self.max_age:
            return None, "stale_quote"
        return (price, source, normalized), None

    def _classify(
        self,
        *,
        symbol: str,
        exchange_result: MarketSnapshot | BaseException,
        reference_row: dict[str, Any] | None,
        as_of: datetime,
    ) -> ValuationQuote:
        issues: list[str] = []
        exchange_candidate = None
        if isinstance(exchange_result, BaseException):
            issues.append("exchange_unavailable")
        else:
            exchange_candidate, issue = self._candidate(
                value=exchange_result.last_price,
                source=exchange_result.exchange,
                timestamp=exchange_result.timestamp,
                as_of=as_of,
            )
            if issue:
                issues.append(issue)

        reference_candidate = None
        if not reference_row:
            issues.append("reference_unavailable")
        else:
            updated = reference_row.get("last_updated_at")
            try:
                reference_time = datetime.fromtimestamp(
                    int(updated), tz=timezone.utc
                ) if updated is not None else None
            except (OverflowError, TypeError, ValueError):
                reference_time = None
            reference_candidate, issue = self._candidate(
                value=reference_row.get("usd"),
                source="COINGECKO",
                timestamp=reference_time,
                as_of=as_of,
            )
            if issue:
                issues.append(issue)

        candidates = [
            item for item in (exchange_candidate, reference_candidate) if item is not None
        ]
        issue_codes = tuple(sorted(set(issues)))
        if len(candidates) == 2:
            primary, reference = candidates
            if abs(primary[0] - reference[0]) / reference[0] > self.max_deviation:
                return ValuationQuote(
                    symbol, None, QuoteQuality.CONFLICTED,
                    (primary[1], reference[1]), max(primary[2], reference[2]),
                    as_of, (*issue_codes, "cross_source_conflict"),
                )
            return ValuationQuote(
                symbol, primary[0], QuoteQuality.CROSS_CHECKED,
                (primary[1], reference[1]), max(primary[2], reference[2]),
                as_of, issue_codes,
            )
        if len(candidates) == 1:
            price, source, timestamp = candidates[0]
            return ValuationQuote(
                symbol, price, QuoteQuality.SINGLE_SOURCE,
                (source,), timestamp, as_of, issue_codes,
            )
        if any(code in issue_codes for code in ("invalid_price", "invalid_timestamp", "future_timestamp")):
            quality = QuoteQuality.INVALID
        elif "stale_quote" in issue_codes:
            quality = QuoteQuality.STALE
        else:
            quality = QuoteQuality.MISSING
        return ValuationQuote(symbol, None, quality, (), None, as_of, issue_codes)
```

Implement `PublicValuationQuoteService.fetch()` so it:

1. sorts and deduplicates symbols;
2. starts exchange snapshots concurrently with `asyncio.gather`;
3. makes one CoinGecko request for the mapped IDs;
4. normalizes aware timestamps to UTC and rejects naive, future, stale, non-finite, or non-positive marks;
5. uses exchange price when two sources agree within `abs(primary-reference) / reference <= 0.02`;
6. uses the only valid source as `single_source`;
7. returns `price=None` for missing, stale, invalid, or conflicted marks;
8. stores only stable issue codes such as `exchange_unavailable`, `reference_unavailable`, `stale_quote`, `invalid_price`, and `cross_source_conflict`.

Implement `_classify()` as a total function: validate the exchange candidate and
the CoinGecko `usd`/`last_updated_at` candidate independently; return
`CROSS_CHECKED` when both are valid and agree, `CONFLICTED` when both are valid
and disagree, `SINGLE_SOURCE` when exactly one is valid, otherwise choose
`INVALID` before `STALE` before `MISSING`. Set `source_timestamp` to the newest
accepted source timestamp and sort/deduplicate issue codes before storing them.

Do not expose exception strings, request URLs, response bodies, or credentials through `issue_codes`.

- [ ] **Step 8: Run Task 1 tests and static checks**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_config.py tests/test_advisor_valuation_quotes.py \
  tests/test_rest_market.py -q
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m ruff check \
  crypto_quant/advisor/config.py crypto_quant/advisor/valuation_quotes.py \
  tests/test_advisor_config.py tests/test_advisor_valuation_quotes.py
```

Expected: all selected tests pass and Ruff reports no errors.

- [ ] **Step 9: Commit Task 1**

```bash
git add config/agent.yaml crypto_quant/advisor/config.py \
  crypto_quant/advisor/valuation_quotes.py tests/test_advisor_config.py \
  tests/test_advisor_valuation_quotes.py
git commit -m "feat: add strict portfolio valuation quotes"
```

---

### Task 2: Full-Portfolio Valuation, Risk Veto, Brief, and Alerts

**Files:**
- Modify: `crypto_quant/advisor/portfolio_tracker.py:18-319`
- Modify: `crypto_quant/advisor/agent.py:43-675`
- Modify: `crypto_quant/advisor/daily_brief.py:12-390`
- Modify: `crypto_quant/advisor/alerting.py:20-299`
- Modify: `tests/test_advisor_portfolio.py`
- Modify: `tests/test_advisor_orchestration.py`
- Modify: `tests/test_advisor_alerting.py`
- Modify: `tests/test_advisor_scheduled_runner.py`

**Interfaces:**
- Consumes: Task 1 `AgentConfig.allowed_position_symbols`, `coin_id_by_symbol`, `ValuationQuoteBatch`, and `PublicValuationQuoteService.fetch()`.
- Produces: `PortfolioProfile`, `PositionValue`, `PortfolioTracker.set_profile()`, `PortfolioTracker.position_values()`, and schema version 2 local state.
- Produces: `PortfolioPositionBrief` and expanded `PortfolioBrief` limit/provenance fields.
- Produces: `PortfolioAlertSnapshot` fields embedded in `AlertSnapshot`; Task 3 serializes them through CLI and scheduled audits.

- [ ] **Step 1: Write failing portfolio whitelist, profile, date-boundary, and breakdown tests**

Add these focused tests in `tests/test_advisor_portfolio.py`:

```python
def tracker_with_personal_symbols(tmp_path: Path) -> PortfolioTracker:
    return PortfolioTracker(
        tmp_path / "portfolio.json",
        allowed_symbols=frozenset(
            {"BTC/USDT", "ETH/USDT", "HYPE/USDT", "AAVE/USDT"}
        ),
        timezone_name="Asia/Shanghai",
    )


def test_manual_positions_require_configured_whitelist(tmp_path: Path) -> None:
    tracker = tracker_with_personal_symbols(tmp_path)
    tracker.add_position("HYPE/USDT", Decimal("20"), Decimal("70"))

    with pytest.raises(ValueError, match="configured portfolio symbol"):
        tracker.add_position("UNKNOWN/USDT", Decimal("1"), Decimal("1"))


def test_profile_is_retrospective_and_does_not_seed_drawdown(tmp_path: Path) -> None:
    tracker = tracker_with_personal_symbols(tmp_path)
    tracker.set_profile(
        lifetime_invested=Decimal("80000"),
        lifetime_peak=Decimal("200000"),
    )

    assert tracker.profile.lifetime_invested == Decimal("80000")
    assert tracker.profile.lifetime_peak == Decimal("200000")
    assert tracker.max_drawdown() == (Decimal("0"), 0)


def test_daily_drawdown_uses_asia_shanghai_calendar_day(tmp_path: Path) -> None:
    tracker = tracker_with_personal_symbols(tmp_path)
    tracker.set_cash(Decimal("100"))
    tracker.record_snapshot({}, datetime(2026, 7, 13, 16, 30, tzinfo=timezone.utc))

    assert tracker.daily_drawdown(
        Decimal("90"),
        datetime(2026, 7, 14, 1, 0, tzinfo=timezone.utc),
    ) == Decimal("0.1")


def test_position_values_include_cost_and_role(tmp_path: Path) -> None:
    tracker = tracker_with_personal_symbols(tmp_path)
    tracker.set_cash(Decimal("9000"))
    tracker.add_position("BTC/USDT", Decimal("0.1"), Decimal("79000"))
    tracker.add_position("HYPE/USDT", Decimal("20"), Decimal("70"))

    values = tracker.position_values(
        {"BTC/USDT": Decimal("70000"), "HYPE/USDT": Decimal("63.6")},
        strategy_symbols=frozenset({"BTC/USDT", "ETH/USDT"}),
    )

    by_symbol = {item.symbol: item for item in values}
    assert by_symbol["BTC/USDT"].market_value == Decimal("7000")
    assert by_symbol["BTC/USDT"].unrealized_pnl == Decimal("-900")
    assert by_symbol["HYPE/USDT"].cost_basis == Decimal("1400")
    assert by_symbol["HYPE/USDT"].role == "valuation_only"
```

- [ ] **Step 2: Run portfolio tests and confirm red state**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_portfolio.py -q
```

Expected: failures for constructor arguments, profile, Asia/Shanghai date handling, and position breakdown.

- [ ] **Step 3: Implement schema-v2 portfolio state and deterministic values**

Add immutable value types:

```python
@dataclass(frozen=True, slots=True)
class PortfolioProfile:
    lifetime_invested: Decimal | None = None
    lifetime_peak: Decimal | None = None


@dataclass(frozen=True, slots=True)
class PositionValue:
    symbol: str
    quantity: Decimal
    avg_entry_price: Decimal
    current_price: Decimal | None
    market_value: Decimal | None
    cost_basis: Decimal
    unrealized_pnl: Decimal | None
    position_pct: Decimal | None
    role: str


@dataclass(slots=True)
class ManualPosition:
    symbol: str
    quantity: Decimal
    avg_entry_price: Decimal
    recorded_at: datetime
    entry_date: datetime | None = None
    notes: str = ""
    tags: list[str] = field(default_factory=list)
```

Change `PortfolioTracker.__init__` to accept `allowed_symbols` and
`timezone_name`, defaulting to the Phase-1 BTC/ETH set and Asia/Shanghai. Use
`ZoneInfo(timezone_name)` for `_calendar_date()` and daily-drawdown grouping.

Enforce the configured whitelist before mutation:

```python
if symbol not in self.allowed_symbols:
    raise ValueError(f"symbol is not a configured portfolio symbol: {symbol}")
```

Persist this schema atomically:

```json
{
  "version": 2,
  "cash": "9000",
  "quote_currency": "USDT",
  "profile": {
    "lifetime_invested": "80000",
    "lifetime_peak": "200000"
  },
  "positions": {},
  "history": []
}
```

Support strict loading of valid version-1 state by treating its stored
`entry_date` as both legacy entry date and recording timestamp. Reject unknown
versions, unconfigured symbols, invalid decimals, naive timestamps, and
malformed profile values without overwriting the original file.

Implement partial position rows without partial NAV. Available marks may show a
market value, but every position percentage remains `None` unless all non-zero
positions are usable:

```python
def position_values(
    self,
    prices: dict[str, Decimal],
    *,
    strategy_symbols: frozenset[str],
) -> tuple[PositionValue, ...]:
    full_valuation = all(
        position.quantity == 0
        or (
            (price := prices.get(symbol)) is not None
            and price.is_finite()
            and price > 0
        )
        for symbol, position in self.manual_positions.items()
    )
    nav = self.nav(prices) if full_valuation else None
    values: list[PositionValue] = []
    for symbol, position in sorted(self.manual_positions.items()):
        if position.quantity == 0:
            continue
        price = prices.get(symbol)
        usable = price is not None and price.is_finite() and price > 0
        market_value = position.quantity * price if usable and price else None
        cost_basis = position.quantity * position.avg_entry_price
        values.append(
            PositionValue(
                symbol=symbol,
                quantity=position.quantity,
                avg_entry_price=position.avg_entry_price,
                current_price=price if usable else None,
                market_value=market_value,
                cost_basis=cost_basis,
                unrealized_pnl=(market_value - cost_basis) if market_value is not None else None,
                position_pct=(market_value / nav) if market_value is not None and nav else None,
                role="strategy" if symbol in strategy_symbols else "valuation_only",
            )
        )
    return tuple(values)
```

- [ ] **Step 4: Re-run portfolio tests**

Run the Step 2 command.

Expected: all portfolio tests pass, including existing corrupt-state and atomic-write coverage.

- [ ] **Step 5: Write failing orchestration tests for strategy isolation and fail-closed valuation**

Add an injected deterministic quote-service fake:

```python
class FakeValuationQuoteService:
    def __init__(self, quotes: dict[str, ValuationQuote]) -> None:
        self.quotes = quotes
        self.calls: list[tuple[tuple[str, ...], datetime]] = []

    async def fetch(
        self,
        symbols: tuple[str, ...],
        *,
        as_of: datetime,
    ) -> ValuationQuoteBatch:
        self.calls.append((symbols, as_of))
        return ValuationQuoteBatch(
            as_of=as_of,
            quotes={symbol: self.quotes[symbol] for symbol in symbols},
        )
```

Then add these assertions in `tests/test_advisor_orchestration.py`:

```python
@pytest.mark.asyncio
async def test_daily_cycle_analyzes_only_btc_eth_but_values_every_holding(
    tmp_path: Path,
) -> None:
    config = load_agent_config("config/agent.yaml")
    tracker = PortfolioTracker(
        tmp_path / "portfolio.json",
        allowed_symbols=config.allowed_position_symbols,
    )
    tracker.set_cash(Decimal("9000"))
    tracker.add_position("BTC/USDT", Decimal("0.1"), Decimal("79000"))
    tracker.add_position("HYPE/USDT", Decimal("20"), Decimal("70"))
    market = FakeMarketData(NOW)
    quotes = FakeValuationQuoteService(
        {
            "BTC/USDT": good_quote("BTC/USDT", "70000", NOW),
            "HYPE/USDT": good_quote("HYPE/USDT", "63.6", NOW),
        }
    )
    agent = InvestmentAdvisorAgent(
        config,
        market_data=market,
        valuation_quotes=quotes,
        portfolio_tracker=tracker,
    )

    brief = await agent.run_daily_cycle(now=NOW)

    assert len(market.calls) == 6
    assert {section.symbol for section in brief.symbol_sections} == {
        "BTC/USDT", "ETH/USDT"
    }
    assert quotes.calls == [(("BTC/USDT", "HYPE/USDT"), NOW)]
    assert brief.portfolio_section.total_nav == Decimal("17272")
    assert {item.symbol for item in brief.portfolio_section.positions} == {
        "BTC/USDT", "HYPE/USDT"
    }


@pytest.mark.asyncio
async def test_missing_alt_quote_skips_snapshot_and_vetoes_btc_increase(
    tmp_path: Path,
) -> None:
    agent, tracker = personal_agent_with_missing_hype_quote(tmp_path)

    brief = await agent.run_daily_cycle(now=NOW)

    btc = next(item for item in brief.symbol_sections if item.symbol == "BTC/USDT")
    assert brief.portfolio_section.valuation_status == "unavailable"
    assert brief.portfolio_section.snapshot_recorded is False
    assert tracker.history == []
    assert btc.advice_action in {"观望", "持有"}
    assert btc.target_position == btc.current_position
```

Add a cap test where valuation-only exposure is 30% and BTC is 34%; a candidate
BTC target must reduce to 30% because the full portfolio already exceeds 60%.
Add a separate case with valuation-only exposure at 20% and BTC at 34%; a
candidate above 35% must clamp to the 35% single-symbol limit.
Add a two-strategy-symbol case where valuation-only exposure is 20% and both
BTC and ETH candidates target 35%; the deterministic combined BTC/ETH targets
must sum to at most 40%, not 60%.
Assert the corresponding cash suggestion is 40% when complete target exposure
is 60%.

- [ ] **Step 6: Run orchestration tests and confirm red state**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_orchestration.py tests/test_advisor_risk_policy.py -q
```

Expected: failures for missing `valuation_quotes` injection, extra portfolio position details, and full-portfolio budget use.

- [ ] **Step 7: Integrate the quote batch without widening strategy loops**

Add a protocol and constructor argument in `agent.py`:

```python
class ValuationQuoteService(Protocol):
    async def fetch(
        self,
        symbols: tuple[str, ...],
        *,
        as_of: datetime,
    ) -> ValuationQuoteBatch:
        raise NotImplementedError


def __init__(
    self,
    config: AgentConfig,
    *,
    market_data: MarketDataService | None = None,
    valuation_quotes: ValuationQuoteService | None = None,
    portfolio_tracker: PortfolioTracker | None = None,
    state_dir: Path | None = None,
    audit_writer: AuditWriter | None = None,
) -> None:
    self.config = config
    primary = BinanceSpotMarketData()
    coingecko = CoinGeckoMarketData()
    self.market_data = market_data or CompositeMarketDataService(
        primary, fallbacks=[], coingecko=coingecko
    )
    self.valuation_quotes = valuation_quotes or PublicValuationQuoteService(
        exchange=primary,
        coingecko=coingecko,
        coin_id_by_symbol=config.coin_id_by_symbol,
        max_age=timedelta(minutes=config.valuation.max_quote_age_minutes),
        max_deviation=config.data_quality.max_cross_source_deviation_pct,
    )
    state_root = state_dir or Path("state")
    self.portfolio = portfolio_tracker or PortfolioTracker(
        state_file=state_root / "advisor_portfolio.json",
        allowed_symbols=config.allowed_position_symbols,
        timezone_name=config.schedule.timezone,
    )
    self.audit_writer = audit_writer or AuditWriter(state_root / "advisor-runs.jsonl")
    self.market_engine = MarketStateEngine(**asdict(config.market_state))
    self.fusion_engine = SignalFusionEngine(
        max_position_pct=config.portfolio.max_position_pct,
        max_total_crypto_pct=config.portfolio.max_total_crypto_pct,
        **asdict(config.signal_fusion),
    )
    self.data_validator = MarketDataValidator(config.data_quality)
    self.risk_policy = RiskPolicy(config.portfolio, config.risk)
    self.brief_generator = DailyBriefGenerator(
        max_daily_drawdown_pct=config.risk.max_daily_drawdown_pct,
        max_total_drawdown_pct=config.risk.max_total_drawdown_pct,
        timezone_offset=config.timezone_offset,
    )
    self._recent_pnls: list[tuple[datetime, Decimal]] = []
    self._last_report_time: datetime | None = None
```

Production defaults must share provider objects but keep separate paths. Client
construction performs no network access, so tests with empty portfolios remain
offline; tests with positions must inject `valuation_quotes` explicitly:

In daily and quick-check runs:

1. fetch candles only for `config.strategy_symbols`;
2. sort non-zero manual position symbols;
3. fetch one valuation batch at the same `cycle_time`, or construct an empty
   batch locally when there are no non-zero positions;
4. pass `quote_batch.usable_prices()` to the tracker;
5. treat any non-usable required quote as unavailable;
6. compute `current_positions` only for strategy symbols;
7. pass the full `portfolio_brief.crypto_ratio` into every `RiskContext`;
8. never add valuation symbols to market states, signal fusion, target clamping, or symbol sections.

Change portfolio target clamping to reserve the valuation-only exposure first:

```python
def _clamp_portfolio_targets(
    self,
    advices: dict[str, TradingAdvice],
    current_positions: dict[str, Decimal],
    valuation_only_ratio: Decimal,
) -> dict[str, TradingAdvice]:
    cap = max(
        Decimal("0"),
        self.config.portfolio.max_total_crypto_pct - valuation_only_ratio,
    )
    total = sum(
        (item.target_position_pct for item in advices.values()),
        Decimal("0"),
    )
    if total <= cap or total <= 0:
        return advices
    clamped: dict[str, TradingAdvice] = {}
    allocated = Decimal("0")
    symbols = sorted(advices)
    for index, symbol in enumerate(symbols):
        item = advices[symbol]
        if index == len(symbols) - 1:
            target = max(Decimal("0"), cap - allocated)
        else:
            target = item.target_position_pct * cap / total
            allocated += target
        current = current_positions[symbol]
        if target > current:
            action = (
                AdviceAction.MINOR_ADD
                if item.action is AdviceAction.MINOR_ADD
                else AdviceAction.INCREASE
            )
        elif target < current:
            action = AdviceAction.EXIT if target == 0 else AdviceAction.REDUCE
        else:
            action = AdviceAction.HOLD if current > 0 else AdviceAction.WATCH
        clamped[symbol] = replace(
            item,
            action=action,
            target_position_pct=target,
            reason=item.reason + "；目标仓位已按完整组合上限统一收紧",
        )
    return clamped
```

Keep the sorted-symbol, exact-last-remainder behavior; do not round through
`float`.

Compute the cash suggestion from the complete target exposure instead of a
hard-coded 50% floor:

```python
strategy_target = sum(
    (item.target_position_pct for item in symbol_advices.values()),
    Decimal("0"),
)
complete_target = min(
    self.config.portfolio.max_total_crypto_pct,
    strategy_target + portfolio_brief.valuation_only_ratio,
)
cash_suggestion = (
    None
    if portfolio_brief.valuation_status != "available"
    else Decimal("1") - complete_target
)
```

Add the report contracts needed by the orchestration path in `daily_brief.py`:

```python
@dataclass(frozen=True, slots=True)
class PortfolioPositionBrief:
    symbol: str
    role: str
    quantity: Decimal
    avg_entry_price: Decimal
    current_price: Decimal | None
    market_value: Decimal | None
    cost_basis: Decimal
    unrealized_pnl: Decimal | None
    position_pct: Decimal | None
    quote_quality: str
    quote_sources: tuple[str, ...]
    quote_timestamp: datetime | None


@dataclass(frozen=True, slots=True)
class PortfolioBrief:
    total_nav: Decimal
    cash_ratio: Decimal
    crypto_ratio: Decimal
    strategy_ratio: Decimal
    valuation_only_ratio: Decimal
    total_unrealized_pnl: Decimal
    total_realized_pnl: Decimal
    max_drawdown_pct: Decimal
    daily_drawdown_pct: Decimal
    days_since_high: int
    position_count: int
    positions: tuple[PortfolioPositionBrief, ...]
    portfolio_issue_symbols: tuple[str, ...]
    total_crypto_limit_exceeded: bool
    strategy_limit_symbols: tuple[str, ...]
    valuation_status: str = "available"
    snapshot_recorded: bool = True
```

Build report rows by joining numeric `PositionValue` records with quote
provenance; this helper contains no advice fields:

```python
def _position_briefs(
    values: tuple[PositionValue, ...],
    quote_batch: ValuationQuoteBatch,
) -> tuple[PortfolioPositionBrief, ...]:
    rows: list[PortfolioPositionBrief] = []
    for value in values:
        quote = quote_batch.quotes[value.symbol]
        rows.append(
            PortfolioPositionBrief(
                symbol=value.symbol,
                role=value.role,
                quantity=value.quantity,
                avg_entry_price=value.avg_entry_price,
                current_price=value.current_price,
                market_value=value.market_value,
                cost_basis=value.cost_basis,
                unrealized_pnl=value.unrealized_pnl,
                position_pct=value.position_pct,
                quote_quality=quote.quality.value,
                quote_sources=quote.sources,
                quote_timestamp=quote.source_timestamp,
            )
        )
    return tuple(rows)
```

Pass these rows into revised `to_portfolio_brief()` and
`unavailable_portfolio_brief()` methods. Those methods compute strategy and
valuation-only ratios only when the full valuation is available, set
`portfolio_issue_symbols` from unusable quotes, and precompute the boolean
35%/60% limit fields used by alerts.

Write normalized quote metadata and issue codes into the advisor audit row, but
never exception strings or raw payloads.

- [ ] **Step 8: Add report and alert tests before implementation**

In `tests/test_advisor_alerting.py`, create a brief fixture whose symbol sections
contain BTC/ETH only and whose portfolio contains a degraded HYPE quote. Assert:

```python
def test_portfolio_quote_degradation_alerts_without_alt_action_event() -> None:
    previous = snapshot_from_brief(brief_with_portfolio_quality("available", ()))
    current = snapshot_from_brief(
        brief_with_portfolio_quality("unavailable", ("HYPE/USDT",))
    )

    events = detect_alerts(previous, current)

    assert [event.kind for event in events] == ["portfolio_data_degraded"]
    assert events[0].symbol is None
    assert all(event.kind != "action_change" for event in events)


def test_portfolio_limit_crossing_alerts_only_on_worsening() -> None:
    previous = snapshot_from_brief(brief_with_crypto_ratio(Decimal("0.59")))
    current = snapshot_from_brief(brief_with_crypto_ratio(Decimal("0.61")))

    events = detect_alerts(previous, current)

    assert [event.kind for event in events] == ["total_crypto_limit_crossed"]
    assert detect_alerts(current, previous) == []


def test_strategy_limit_crossing_uses_portfolio_precomputed_symbols() -> None:
    previous = snapshot_from_brief(brief_with_strategy_limits(()))
    current = snapshot_from_brief(brief_with_strategy_limits(("BTC/USDT",)))

    events = detect_alerts(previous, current)

    assert [event.kind for event in events] == ["strategy_limit_crossed"]
    assert events[0].symbol == "BTC/USDT"
```

In `tests/test_advisor_scheduled_runner.py`, assert a portfolio degradation event
is deduplicated for 24 hours and the notification audit still excludes title and body.

- [ ] **Step 9: Implement position-rich rendering and portfolio alert snapshots**

Render a dedicated Markdown table and the sentence
`山寨币仅计入组合风险，不生成加仓建议。` Keep structured symbol sections
strictly BTC/ETH. List `single_source` rows as provenance warnings in the daily
brief and audit, but do not create a phone alert unless the quote becomes
missing, stale, invalid, or conflicted.

Extend `AlertSnapshot` with deterministic portfolio fields:

```python
portfolio_valuation_status: str
portfolio_issue_symbols: tuple[str, ...]
total_crypto_limit_exceeded: bool
strategy_limit_symbols: tuple[str, ...]
```

Detect only worsening transitions. Serialize the new fields in alert-state
version 2, while strictly loading valid version-1 state with safe defaults.

- [ ] **Step 10: Run Task 2 tests and perform the single mid-point review**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_portfolio.py tests/test_advisor_orchestration.py \
  tests/test_advisor_risk_policy.py tests/test_advisor_alerting.py \
  tests/test_advisor_scheduled_runner.py -q
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m ruff check \
  crypto_quant/advisor/portfolio_tracker.py crypto_quant/advisor/agent.py \
  crypto_quant/advisor/daily_brief.py crypto_quant/advisor/alerting.py \
  tests/test_advisor_portfolio.py tests/test_advisor_orchestration.py \
  tests/test_advisor_alerting.py tests/test_advisor_scheduled_runner.py
```

Expected: selected tests and Ruff pass. Review the diff once for strategy-loop
isolation, state corruption behavior, Decimal-only calculations, timestamp
consistency, and accidental execution imports. Fix any review finding before
the Task 2 commit.

- [ ] **Step 11: Commit Task 2**

```bash
git add crypto_quant/advisor/portfolio_tracker.py \
  crypto_quant/advisor/agent.py crypto_quant/advisor/daily_brief.py \
  crypto_quant/advisor/alerting.py tests/test_advisor_portfolio.py \
  tests/test_advisor_orchestration.py tests/test_advisor_alerting.py \
  tests/test_advisor_scheduled_runner.py
git commit -m "feat: include risk-only assets in portfolio controls"
```

---

### Task 3: CLI, Audit Contract, Personal Setup, Documentation, and Final Integration

**Files:**
- Modify: `main_agent.py:20-303`
- Modify: `crypto_quant/advisor/audit.py` only if normalized quote metadata needs an existing serializer adjustment
- Modify: `README.md:90-180`
- Modify: `tests/test_advisor_cli.py`
- Modify: `tests/test_advisor_audit.py`
- Modify: `tests/test_advisor_launchd.py`
- Modify: `docs/superpowers/specs/2026-07-13-crypto-investment-advisor-design.md` with a short superseding note that links the approved extension spec
- Local-only after merge: `state/advisor_portfolio.json`
- System-only after verification: existing `~/Library/LaunchAgents/com.crypto-advisor.*.plist`

**Interfaces:**
- Consumes: Task 2 portfolio/profile/report/alert interfaces.
- Produces: `profile set`, `profile show`, strict position commands, expanded `brief_to_dict()`, documented setup, initialized local state, and re-enabled reviewed launchd jobs.
- Does not produce: any trade execution, private exchange connection, credential file, cron job, or committed portfolio state.

- [ ] **Step 1: Write failing CLI and JSON-contract tests**

Update `tests/test_advisor_cli.py`:

```python
def test_check_rejects_valuation_only_asset() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["check", "HYPE/USDT"])


def test_position_parser_accepts_symbol_then_runtime_whitelist_validates() -> None:
    args = build_parser().parse_args(
        ["position", "add", "HYPE/USDT", "20", "70"]
    )
    assert args.symbol == "HYPE/USDT"


def test_profile_parser_accepts_confirmed_lifetime_values() -> None:
    args = build_parser().parse_args(
        ["profile", "set", "80000", "200000"]
    )
    assert args.lifetime_invested == Decimal("80000")
    assert args.lifetime_peak == Decimal("200000")


def test_brief_json_contains_positions_but_alt_has_no_action() -> None:
    payload = brief_to_dict(fixed_personal_brief())

    assert {item["symbol"] for item in payload["symbols"]} == {
        "BTC/USDT", "ETH/USDT"
    }
    hype = next(
        item for item in payload["portfolio"]["positions"]
        if item["symbol"] == "HYPE/USDT"
    )
    assert hype["role"] == "valuation_only"
    assert "action" not in hype
    assert "target_position_pct" not in hype
```

Add an audit test proving quote source, timestamps, quality, and stable issue
codes are present while `body`, `title`, raw errors, URLs, and credential-like
keys are absent.

- [ ] **Step 2: Run CLI and audit tests and confirm red state**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_cli.py tests/test_advisor_audit.py -q
```

Expected: failures for profile commands, runtime position validation, expanded JSON, and quote audit metadata.

- [ ] **Step 3: Implement strict CLI behavior and serialization**

Keep `SUPPORTED_SYMBOLS = ("BTC/USDT", "ETH/USDT")` for `check`, but remove
argparse `choices` from position add/remove so validation can use the loaded
config. Before mutation, enforce:

```python
if args.symbol not in agent.config.allowed_position_symbols:
    raise ValueError(f"unsupported portfolio symbol: {args.symbol}")
```

Add profile commands:

```python
profile_parser = subparsers.add_parser("profile", help="Manage local profile facts")
profile_sub = profile_parser.add_subparsers(dest="profile_cmd", required=True)
profile_set = profile_sub.add_parser("set")
profile_set.add_argument("lifetime_invested", type=non_negative_decimal)
profile_set.add_argument("lifetime_peak", type=non_negative_decimal)
profile_sub.add_parser("show")
```

Implement `run_profile()` so `set` calls `PortfolioTracker.set_profile()` and
returns only finite, non-negative normalized decimals. Do not require lifetime
peak to exceed cumulative invested capital because deposits may occur across
multiple loss periods. `show` prints local profile facts without holdings notes.

Expand `brief_to_dict()` with `strategy_ratio`, `valuation_only_ratio`, limit
usage, and a `positions` array whose valuation-only rows never contain action,
confidence, trigger, or target fields.

- [ ] **Step 4: Update documentation and launchd contract tests**

Document these exact guarantees in README:

- BTC/ETH-only strategy advice;
- public quote-only valuation for seven approved alts;
- 35%/60%, 5%/10%, 30-minute, and 2% rules;
- personal state commands;
- no cron; launchd is the sole scheduler;
- SendKey only through `launchctl setenv` and must be reset after login/reboot;
- missing or conflicted marks prohibit increased exposure.

Add a short note to the Phase-1 design that the risk-only extension spec
supersedes its two-symbol *valuation* limitation but not its two-symbol strategy
limitation.

Extend `tests/test_advisor_launchd.py` to assert both plist templates point to
`main_agent.py scheduled`, use 08:00 and `(0, 4, 12, 16, 20)`, contain no
`daily_brief_push.py`, cron command, credential name, or credential literal.

- [ ] **Step 5: Run all Task 3 tests**

Run:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest \
  tests/test_advisor_cli.py tests/test_advisor_audit.py \
  tests/test_advisor_launchd.py tests/test_advisor_notification.py -q
```

Expected: all selected tests pass.

- [ ] **Step 6: Run the final repository verification gate**

Run from `/private/tmp/BIBI-codex-alt-risk`:

```bash
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m pytest -q
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m ruff check \
  crypto_quant/advisor main_agent.py tests/test_advisor_*.py
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python -m mypy \
  --follow-imports=skip crypto_quant/advisor main_agent.py
plutil -lint scripts/com.crypto-advisor.daily.plist.example
plutil -lint scripts/com.crypto-advisor.events.plist.example
git diff --check
```

Run credential and boundary scans without printing matched secret values:

```bash
test -z "$(rg -l --hidden --glob '!.git/**' --glob '!.venv/**' \
  'SCT[0-9A-Za-z_-]{12,}' .)"
test -z "$(rg -l 'crypto_quant\.execution|submit_live_order|BINANCE_API_SECRET' \
  crypto_quant/advisor main_agent.py)"
test -z "$(rg -l 'daily_brief_push|crontab' \
  scripts/com.crypto-advisor.*.plist.example)"
if git log -p --all | rg -q 'SCT[0-9A-Za-z_-]{12,}'; then exit 1; fi
```

Expected: full tests pass; touched-scope Ruff and Mypy pass; both plists are OK;
diff and security scans are empty. Pre-existing lint warnings outside touched
scope do not authorize unrelated edits.

- [ ] **Step 7: Perform one final review and commit Task 3**

Review only once for:

- strategy/valuation separation;
- no target/action fields for valuation-only assets;
- fail-closed quote handling;
- local-state corruption protection;
- exact personal limits and 08:00 schedule;
- no private API or execution imports;
- no credential, cron, report, or real state staged.

Then commit:

```bash
git add main_agent.py crypto_quant/advisor/audit.py README.md \
  tests/test_advisor_cli.py tests/test_advisor_audit.py \
  tests/test_advisor_launchd.py \
  docs/superpowers/specs/2026-07-13-crypto-investment-advisor-design.md
git commit -m "feat: expose risk-only portfolio reporting"
```

Omit `crypto_quant/advisor/audit.py` from `git add` if no serializer change was
needed. Confirm `git status --short` is empty before integration.

- [ ] **Step 8: Integrate the reviewed branch into clean main**

Before merging, verify `/Users/xuchenglang1/Documents/BIBI` is clean and still at
the expected reviewed base or an explicitly reviewed descendant:

```bash
git -C /Users/xuchenglang1/Documents/BIBI status --short --branch
git -C /Users/xuchenglang1/Documents/BIBI log -3 --oneline
```

Merge without importing the Kimi backup:

```bash
git -C /Users/xuchenglang1/Documents/BIBI merge --ff-only \
  codex/alt-risk-portfolio
```

Re-run the full verification gate from main. If fast-forward is not possible,
stop and inspect history; do not force, reset, or auto-resolve conflicts.

- [ ] **Step 9: Initialize the ignored personal state and establish baseline**

From reviewed main, with launchd still unloaded:

```bash
.venv/bin/python main_agent.py cash 9000
.venv/bin/python main_agent.py profile set 80000 200000
.venv/bin/python main_agent.py position add BTC/USDT 0.1 79000
.venv/bin/python main_agent.py position add HYPE/USDT 20 70
.venv/bin/python main_agent.py position add AAVE/USDT 10 93
.venv/bin/python main_agent.py position add SUI/USDT 1077 1.8
.venv/bin/python main_agent.py position add SOL/USDT 10 95
.venv/bin/python main_agent.py position add ORDI/USDT 100 7
.venv/bin/python main_agent.py position add FET/USDT 1142 0.25
.venv/bin/python main_agent.py position add TRUMP/USDT 100 65
.venv/bin/python main_agent.py position list
.venv/bin/python main_agent.py profile show
.venv/bin/python main_agent.py brief --format json --output state/latest-brief.json
```

The brief command must succeed with eight public position marks, write exactly one initial
NAV snapshot, contain only BTC/ETH in `symbols`, and contain all eight non-cash
positions in `portfolio.positions`. If any quote is unavailable, do not invent a
baseline and do not enable launchd.

- [ ] **Step 10: Re-enable only reviewed 08:00 launchd jobs and push main**

First perform yes/no-only checks outside the sandbox: SendKey present, crontab
absent, daily launchd unloaded, and event launchd unloaded. Lint the installed
plists and confirm both still point to `/Users/xuchenglang1/Documents/BIBI`.

Then bootstrap:

```bash
launchctl bootstrap "gui/$(id -u)" \
  "$HOME/Library/LaunchAgents/com.crypto-advisor.daily.plist"
launchctl bootstrap "gui/$(id -u)" \
  "$HOME/Library/LaunchAgents/com.crypto-advisor.events.plist"
```

Verify both labels are loaded without printing their environment. Do not create
a cron entry and do not send an immediate test notification.

Finally push the reviewed main branch:

```bash
git -C /Users/xuchenglang1/Documents/BIBI push crypto-advisor main
```

Expected final state: main and `crypto-advisor/main` point to the same reviewed
commit; worktree is clean; 08:00 daily and four-hour event launchd jobs are
loaded; crontab is absent; portfolio state remains ignored; no credential has
been printed, committed, or copied into a plist.

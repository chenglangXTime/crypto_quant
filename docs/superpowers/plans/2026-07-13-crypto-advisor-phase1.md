# Crypto Advisor Phase 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver a deterministic, read-only BTC/ETH advisor that validates public market data, values manually entered positions at current prices, applies risk vetoes, and produces auditable Markdown/JSON briefs without any private exchange or order-execution path.

**Architecture:** Keep the existing advisor modules, add focused configuration, data-quality, risk-policy, and audit boundaries, then make `InvestmentAdvisorAgent` orchestrate one immutable analysis batch. Numeric decisions remain deterministic; rendering consumes structured results and never changes actions or target allocations.

**Tech Stack:** Python 3.11+, standard-library `asyncio`/`dataclasses`/`decimal`/`json`, existing REST market-data clients, PyYAML, pytest, pytest-asyncio, Ruff, mypy.

## Global Constraints

- Scope is Phase 1 only: trusted read-only core, local Markdown/JSON output, and local audit records.
- Symbols are `BTC/USDT` and `ETH/USDT`; intervals are `1h`, `4h`, and `1d`.
- Advice horizon is 48–168 hours; 4h/1d determine regime and 1h only refines timing/risk.
- No private exchange API, API secret, signed request, order, withdrawal, leverage, derivative, or automatic execution capability.
- Data that is stale, conflicted, malformed, or insufficient must never produce an increase recommendation.
- Position percentages use current prices, never average entry price.
- Every successful analysis records a NAV snapshot and a JSONL audit event.
- Same input and configuration must produce the same structured advice; timestamps and run IDs are the only allowed differences.
- All risk and strategy settings must be loaded from one versioned advisor configuration.
- Per user request, do not commit after individual tasks. Keep changes local and create one unified commit only after the complete phase passes verification and the user authorizes submission.
- Existing untracked advisor files belong to the user; preserve their useful behavior and do not delete them wholesale.

## Scope Decomposition

This plan implements Phase 1 from the approved design. Two later plans will cover:

1. Scheduled 08:00 reports, four-hour event checks, notification sinks, and trusted information summaries.
2. Multi-year datasets, walk-forward evaluation, transaction-cost stress tests, benchmarks, and personal risk calibration.

---

### Task 1: Versioned Advisor Configuration

**Files:**
- Create: `crypto_quant/advisor/config.py`
- Modify: `config/agent.yaml`
- Modify: `crypto_quant/advisor/__init__.py`
- Modify: `main_agent.py`
- Create: `tests/test_advisor_config.py`

**Interfaces:**
- Consumes: JSON-compatible YAML at `config/agent.yaml`.
- Produces: `load_agent_config(path: str | Path) -> AgentConfig` and nested frozen configuration dataclasses.

- [ ] **Step 1: Create the failing configuration tests**

```python
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_quant.advisor.config import load_agent_config


def test_load_agent_config_wires_every_engine_section(tmp_path: Path) -> None:
    path = tmp_path / "agent.json"
    path.write_text(
        """{
          "rule_version": "advisor-v1",
          "agent": {
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "intervals": ["1h", "4h", "1d"],
            "report_interval_hours": 24,
            "timezone_offset": 8
          },
          "portfolio": {
            "max_position_pct": "0.25",
            "max_total_crypto_pct": "0.50"
          },
          "market_state": {
            "donchian_window_1h": 20,
            "donchian_window_4h": 18,
            "donchian_window_1d": 7,
            "volatility_period": 14,
            "consolidation_threshold": "0.03",
            "high_volatility_threshold": "0.05"
          },
          "signal_fusion": {
            "volatility_reduce_threshold": "0.04",
            "consolidation_reduce_threshold": "0.03",
            "trend_follow_min_confidence": "0.70",
            "cooldown_after_loss_bars": 72
          },
          "risk": {
            "max_daily_drawdown_pct": "0.02",
            "max_total_drawdown_pct": "0.08",
            "max_return_correlation": "0.85"
          },
          "data_quality": {
            "required_bars": {"1h": 25, "4h": 20, "1d": 35},
            "max_age_minutes": {"1h": 120, "4h": 480, "1d": 2880},
            "max_cross_source_deviation_pct": "0.02"
          }
        }""",
        encoding="utf-8",
    )

    config = load_agent_config(path)

    assert config.rule_version == "advisor-v1"
    assert config.symbols == ("BTC/USDT", "ETH/USDT")
    assert config.portfolio.max_position_pct == Decimal("0.25")
    assert config.market_state.donchian_window_4h == 18
    assert config.signal_fusion.trend_follow_min_confidence == Decimal("0.70")
    assert config.risk.max_return_correlation == Decimal("0.85")
    assert config.data_quality.required_bars["1d"] == 35
    assert config.data_quality.max_cross_source_deviation_pct == Decimal("0.02")


def test_load_agent_config_rejects_total_limit_below_single_symbol_limit(tmp_path: Path) -> None:
    path = tmp_path / "invalid.json"
    path.write_text(
        '{"portfolio":{"max_position_pct":"0.25","max_total_crypto_pct":"0.20"}}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="max_total_crypto_pct"):
        load_agent_config(path)
```

- [ ] **Step 2: Run the tests and verify the missing module failure**

Run:

```bash
/opt/homebrew/bin/python3.13 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest tests/test_advisor_config.py -v
```

Expected: collection fails with `ModuleNotFoundError: crypto_quant.advisor.config`.

- [ ] **Step 3: Create the configuration contract and loader**

Create `crypto_quant/advisor/config.py` with these public types and validation rules:

```python
from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class PortfolioPolicyConfig:
    max_position_pct: Decimal = Decimal("0.25")
    max_total_crypto_pct: Decimal = Decimal("0.50")


@dataclass(frozen=True, slots=True)
class MarketStateConfig:
    donchian_window_1h: int = 20
    donchian_window_4h: int = 18
    donchian_window_1d: int = 7
    volatility_period: int = 14
    consolidation_threshold: Decimal = Decimal("0.03")
    high_volatility_threshold: Decimal = Decimal("0.05")


@dataclass(frozen=True, slots=True)
class SignalFusionConfig:
    volatility_reduce_threshold: Decimal = Decimal("0.04")
    consolidation_reduce_threshold: Decimal = Decimal("0.03")
    trend_follow_min_confidence: Decimal = Decimal("0.70")
    cooldown_after_loss_bars: int = 72


@dataclass(frozen=True, slots=True)
class AdvisorRiskConfig:
    max_daily_drawdown_pct: Decimal = Decimal("0.02")
    max_total_drawdown_pct: Decimal = Decimal("0.08")
    max_return_correlation: Decimal = Decimal("0.85")


@dataclass(frozen=True, slots=True)
class DataQualityConfig:
    required_bars: dict[str, int]
    max_age_minutes: dict[str, int]
    max_cross_source_deviation_pct: Decimal


@dataclass(frozen=True, slots=True)
class AgentConfig:
    rule_version: str
    symbols: tuple[str, ...]
    intervals: tuple[str, ...]
    report_interval_hours: int
    timezone_offset: int
    portfolio: PortfolioPolicyConfig
    market_state: MarketStateConfig
    signal_fusion: SignalFusionConfig
    risk: AdvisorRiskConfig
    data_quality: DataQualityConfig


def _decimal(section: dict[str, Any], key: str, default: str) -> Decimal:
    return Decimal(str(section.get(key, default)))


def load_agent_config(path: str | Path) -> AgentConfig:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    agent = raw.get("agent", {})
    portfolio = raw.get("portfolio", {})
    market = raw.get("market_state", {})
    signal = raw.get("signal_fusion", {})
    risk = raw.get("risk", {})
    quality = raw.get("data_quality", {})

    config = AgentConfig(
        rule_version=str(raw.get("rule_version", "advisor-v1")),
        symbols=tuple(agent.get("symbols", ["BTC/USDT", "ETH/USDT"])),
        intervals=tuple(agent.get("intervals", ["1h", "4h", "1d"])),
        report_interval_hours=int(agent.get("report_interval_hours", 24)),
        timezone_offset=int(agent.get("timezone_offset", 8)),
        portfolio=PortfolioPolicyConfig(
            max_position_pct=_decimal(portfolio, "max_position_pct", "0.25"),
            max_total_crypto_pct=_decimal(portfolio, "max_total_crypto_pct", "0.50"),
        ),
        market_state=MarketStateConfig(
            donchian_window_1h=int(market.get("donchian_window_1h", 20)),
            donchian_window_4h=int(market.get("donchian_window_4h", 18)),
            donchian_window_1d=int(market.get("donchian_window_1d", 7)),
            volatility_period=int(market.get("volatility_period", 14)),
            consolidation_threshold=_decimal(market, "consolidation_threshold", "0.03"),
            high_volatility_threshold=_decimal(market, "high_volatility_threshold", "0.05"),
        ),
        signal_fusion=SignalFusionConfig(
            volatility_reduce_threshold=_decimal(
                signal, "volatility_reduce_threshold", "0.04"
            ),
            consolidation_reduce_threshold=_decimal(
                signal, "consolidation_reduce_threshold", "0.03"
            ),
            trend_follow_min_confidence=_decimal(
                signal, "trend_follow_min_confidence", "0.70"
            ),
            cooldown_after_loss_bars=int(signal.get("cooldown_after_loss_bars", 72)),
        ),
        risk=AdvisorRiskConfig(
            max_daily_drawdown_pct=_decimal(risk, "max_daily_drawdown_pct", "0.02"),
            max_total_drawdown_pct=_decimal(risk, "max_total_drawdown_pct", "0.08"),
            max_return_correlation=_decimal(risk, "max_return_correlation", "0.85"),
        ),
        data_quality=DataQualityConfig(
            required_bars={
                str(key): int(value)
                for key, value in quality.get(
                    "required_bars", {"1h": 25, "4h": 20, "1d": 35}
                ).items()
            },
            max_age_minutes={
                str(key): int(value)
                for key, value in quality.get(
                    "max_age_minutes", {"1h": 120, "4h": 480, "1d": 2880}
                ).items()
            },
            max_cross_source_deviation_pct=_decimal(
                quality, "max_cross_source_deviation_pct", "0.02"
            ),
        ),
    )
    if config.portfolio.max_total_crypto_pct < config.portfolio.max_position_pct:
        raise ValueError("max_total_crypto_pct must be >= max_position_pct")
    if set(config.intervals) != {"1h", "4h", "1d"}:
        raise ValueError("intervals must contain exactly 1h, 4h, and 1d")
    for value in (
        config.portfolio.max_position_pct,
        config.portfolio.max_total_crypto_pct,
        config.risk.max_daily_drawdown_pct,
        config.risk.max_total_drawdown_pct,
        config.risk.max_return_correlation,
    ):
        if value < 0 or value > 1:
            raise ValueError("percentage configuration values must be between 0 and 1")
    return config
```

- [ ] **Step 4: Replace `config/agent.yaml` with the validated Phase 1 structure**

Use exactly the JSON body from the first test, keeping `.yaml` because the existing repository uses JSON-compatible YAML files. Do not include `order_limit_per_minute`, absolute order size, execution costs, or any private API setting.

- [ ] **Step 5: Route all imports through the new loader**

In `main_agent.py`, delete the existing local `load_agent_config` function and import:

```python
from crypto_quant.advisor.config import AgentConfig, load_agent_config
```

In `crypto_quant/advisor/__init__.py`, import `AgentConfig` from `crypto_quant.advisor.config` and keep `InvestmentAdvisorAgent` imported from `agent.py`.

- [ ] **Step 6: Run configuration tests and static checks**

Run:

```bash
.venv/bin/python -m pytest tests/test_advisor_config.py -v
.venv/bin/python -m ruff check crypto_quant/advisor/config.py main_agent.py tests/test_advisor_config.py
```

Expected: all configuration tests pass and Ruff reports no errors.

- [ ] **Step 7: Record the local checkpoint without committing**

Run `git status --short` and record the Task 1 file list in the implementation log. Do not run `git add`, `git commit`, or `git push`.

---

### Task 2: Market Data Quality Gate

**Files:**
- Create: `crypto_quant/advisor/data_quality.py`
- Create: `tests/test_advisor_data_quality.py`

**Interfaces:**
- Consumes: `list[KlineData]`, symbol, interval, current time, optional independent reference price, and `DataQualityConfig`.
- Produces: `MarketSeries` with `QualityStatus`, issue codes, source timestamp, and immutable bars.

- [ ] **Step 1: Write failing tests for good, stale, duplicate, and malformed data**

```python
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from crypto_quant.advisor.config import DataQualityConfig
from crypto_quant.advisor.data_quality import MarketDataValidator, QualityStatus
from crypto_quant.data.models import KlineData


NOW = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
CONFIG = DataQualityConfig(
    required_bars={"1h": 3},
    max_age_minutes={"1h": 120},
    max_cross_source_deviation_pct=Decimal("0.02"),
)


def bar(hours_ago: int, close: str = "100") -> KlineData:
    price = Decimal(close)
    return KlineData(
        timestamp=NOW - timedelta(hours=hours_ago),
        symbol="BTC/USDT",
        exchange="TEST",
        interval="1h",
        open=price,
        high=price + 1,
        low=price - 1,
        close=price,
        volume=Decimal("10"),
    )


def test_valid_series_is_good_and_sorted() -> None:
    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [bar(2), bar(1), bar(0)], now=NOW
    )
    assert result.status is QualityStatus.GOOD
    assert result.latest_price == Decimal("100")
    assert result.source_timestamp == NOW


def test_stale_series_is_not_usable_for_increase() -> None:
    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [bar(6), bar(5), bar(4)], now=NOW
    )
    assert result.status is QualityStatus.STALE
    assert "stale" in result.issue_codes


def test_duplicate_timestamp_is_conflicted() -> None:
    duplicate = bar(1)
    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [bar(2), duplicate, duplicate], now=NOW
    )
    assert result.status is QualityStatus.CONFLICTED
    assert "duplicate_timestamp" in result.issue_codes


def test_invalid_ohlc_is_conflicted() -> None:
    invalid = KlineData(
        timestamp=NOW,
        symbol="BTC/USDT",
        exchange="TEST",
        interval="1h",
        open=Decimal("100"),
        high=Decimal("99"),
        low=Decimal("101"),
        close=Decimal("100"),
        volume=Decimal("10"),
    )
    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [bar(2), bar(1), invalid], now=NOW
    )
    assert result.status is QualityStatus.CONFLICTED
    assert "invalid_ohlc" in result.issue_codes


def test_cross_source_price_deviation_is_conflicted() -> None:
    validator = MarketDataValidator(CONFIG)
    result = validator.validate("BTC/USDT", "1h", [bar(2), bar(1), bar(0)], now=NOW)
    result = validator.apply_reference_price(result, Decimal("110"))
    assert result.status is QualityStatus.CONFLICTED
    assert "cross_source_deviation" in result.issue_codes
```

- [ ] **Step 2: Verify the tests fail because the quality module is absent**

Run: `.venv/bin/python -m pytest tests/test_advisor_data_quality.py -v`

Expected: collection fails with `ModuleNotFoundError: crypto_quant.advisor.data_quality`.

- [ ] **Step 3: Implement the quality model and validator**

Create `crypto_quant/advisor/data_quality.py`:

```python
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum

from crypto_quant.advisor.config import DataQualityConfig
from crypto_quant.data.models import KlineData


class QualityStatus(Enum):
    GOOD = "good"
    STALE = "stale"
    CONFLICTED = "conflicted"
    INSUFFICIENT = "insufficient"


@dataclass(frozen=True, slots=True)
class MarketSeries:
    symbol: str
    interval: str
    bars: tuple[KlineData, ...]
    status: QualityStatus
    issue_codes: tuple[str, ...]
    source: str
    source_timestamp: datetime | None

    @property
    def latest_price(self) -> Decimal | None:
        return self.bars[-1].close if self.bars else None

    @property
    def allows_increase(self) -> bool:
        return self.status is QualityStatus.GOOD


class MarketDataValidator:
    def __init__(self, config: DataQualityConfig) -> None:
        self.config = config

    def validate(
        self,
        symbol: str,
        interval: str,
        bars: list[KlineData],
        *,
        now: datetime | None = None,
        extra_issue_codes: tuple[str, ...] = (),
    ) -> MarketSeries:
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ordered = tuple(sorted(bars, key=lambda item: item.timestamp))
        issues: list[str] = list(extra_issue_codes)
        required = self.config.required_bars[interval]

        if len(ordered) < required:
            issues.append("insufficient_bars")
        if any(item.symbol != symbol for item in ordered):
            issues.append("symbol_mismatch")
        if any(item.interval != interval for item in ordered):
            issues.append("interval_mismatch")

        timestamps = [item.timestamp for item in ordered]
        if len(timestamps) != len(set(timestamps)):
            issues.append("duplicate_timestamp")
        if any(item.timestamp.tzinfo is None for item in ordered):
            issues.append("naive_timestamp")
        if any(not self._valid_ohlcv(item) for item in ordered):
            issues.append("invalid_ohlc")

        latest = ordered[-1].timestamp if ordered else None
        max_age = timedelta(minutes=self.config.max_age_minutes[interval])
        if latest is not None and current - latest.astimezone(timezone.utc) > max_age:
            issues.append("stale")

        if "insufficient_bars" in issues:
            status = QualityStatus.INSUFFICIENT
        elif any(
            code in issues
            for code in (
                "symbol_mismatch",
                "interval_mismatch",
                "duplicate_timestamp",
                "naive_timestamp",
                "invalid_ohlc",
            )
        ):
            status = QualityStatus.CONFLICTED
        elif "stale" in issues:
            status = QualityStatus.STALE
        else:
            status = QualityStatus.GOOD

        source = ordered[-1].exchange if ordered else "UNKNOWN"
        return MarketSeries(symbol, interval, ordered, status, tuple(issues), source, latest)

    def apply_reference_price(
        self,
        series: MarketSeries,
        reference_price: Decimal | None,
    ) -> MarketSeries:
        latest = series.latest_price
        if reference_price is None:
            issues = tuple(dict.fromkeys((*series.issue_codes, "cross_check_unavailable")))
            return replace(series, issue_codes=issues)
        if latest is None or latest <= 0:
            return series
        deviation = abs(reference_price - latest) / latest
        if deviation <= self.config.max_cross_source_deviation_pct:
            return series
        issues = tuple(dict.fromkeys((*series.issue_codes, "cross_source_deviation")))
        return replace(series, status=QualityStatus.CONFLICTED, issue_codes=issues)

    @staticmethod
    def _valid_ohlcv(bar: KlineData) -> bool:
        prices = (bar.open, bar.high, bar.low, bar.close)
        return (
            all(value > 0 for value in prices)
            and bar.high >= max(bar.open, bar.close)
            and bar.low <= min(bar.open, bar.close)
            and bar.high >= bar.low
            and bar.volume >= 0
        )
```

- [ ] **Step 4: Run focused tests and type/style checks**

Run:

```bash
.venv/bin/python -m pytest tests/test_advisor_data_quality.py -v
.venv/bin/python -m ruff check crypto_quant/advisor/data_quality.py tests/test_advisor_data_quality.py
.venv/bin/python -m mypy crypto_quant/advisor/data_quality.py
```

Expected: five tests pass; Ruff and mypy report no errors.

- [ ] **Step 5: Record the local checkpoint without committing**

Run `git status --short`; do not stage or commit.

---

### Task 3: Current-Price Portfolio Accounting and Durable NAV History

**Files:**
- Modify: `crypto_quant/advisor/portfolio_tracker.py`
- Create: `tests/test_advisor_portfolio.py`

**Interfaces:**
- Consumes: manually recorded positions plus `dict[str, Decimal]` current prices.
- Produces: current-price position ratios, `PortfolioSnapshot` history, daily/max drawdown, and atomic local persistence.

- [ ] **Step 1: Write failing tests for current-price valuation and persisted history**

```python
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_quant.advisor.portfolio_tracker import PortfolioStateError, PortfolioTracker


def test_position_pct_uses_current_price(tmp_path: Path) -> None:
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    tracker.set_cash(Decimal("50000"))
    tracker.add_position("BTC/USDT", Decimal("1"), Decimal("10000"))
    prices = {"BTC/USDT": Decimal("50000")}
    assert tracker.position_pct("BTC/USDT", prices) == Decimal("0.5")


def test_record_snapshot_persists_nav_history(tmp_path: Path) -> None:
    state = tmp_path / "portfolio.json"
    tracker = PortfolioTracker(state)
    tracker.set_cash(Decimal("50000"))
    tracker.add_position("BTC/USDT", Decimal("1"), Decimal("40000"))
    first = datetime(2026, 7, 12, tzinfo=timezone.utc)
    second = first + timedelta(days=1)
    tracker.record_snapshot({"BTC/USDT": Decimal("50000")}, first)
    tracker.record_snapshot({"BTC/USDT": Decimal("40000")}, second)

    restored = PortfolioTracker(state)
    drawdown, periods = restored.max_drawdown()
    assert len(restored.history) == 2
    assert drawdown == Decimal("0.10")
    assert periods == 1


def test_corrupt_state_is_visible_and_preserved(tmp_path: Path) -> None:
    state = tmp_path / "portfolio.json"
    state.write_text("not-json", encoding="utf-8")
    with pytest.raises(PortfolioStateError, match="Unable to load portfolio state"):
        PortfolioTracker(state)
    assert state.read_text(encoding="utf-8") == "not-json"
```

- [ ] **Step 2: Run the tests and verify signature/state failures**

Run: `.venv/bin/python -m pytest tests/test_advisor_portfolio.py -v`

Expected: failures show `position_pct` has the old signature, `record_snapshot` is absent, and corrupt JSON is silently ignored.

- [ ] **Step 3: Make position percentages use current prices**

Replace `position_pct` with:

```python
def position_pct(self, symbol: str, prices: dict[str, Decimal]) -> Decimal:
    nav = self.nav(prices)
    pos = self.manual_positions.get(symbol)
    price = prices.get(symbol)
    if pos is None or price is None or nav <= 0:
        return Decimal("0")
    return abs(pos.quantity * price) / nav
```

- [ ] **Step 4: Add explicit state errors, snapshot recording, and history persistence**

Add the public exception and method:

```python
class PortfolioStateError(RuntimeError):
    pass


def record_snapshot(
    self,
    prices: dict[str, Decimal],
    timestamp: datetime,
) -> PortfolioSnapshot:
    snapshot = PortfolioSnapshot(
        timestamp=timestamp,
        nav=self.nav(prices),
        cash=self.cash,
        unrealized_pnl=self.total_unrealized_pnl(prices),
        realized_pnl=Decimal("0"),
        margin_usage=Decimal("0"),
    )
    self.history.append(snapshot)
    self.history = self.history[-10000:]
    self._save_state()
    return snapshot
```

Extend `_save_state` with a `history` array and replace direct writes with an atomic temporary file:

```python
data["history"] = [
    {
        "timestamp": item.timestamp.isoformat(),
        "nav": str(item.nav),
        "cash": str(item.cash),
        "unrealized_pnl": str(item.unrealized_pnl),
        "realized_pnl": str(item.realized_pnl),
        "margin_usage": str(item.margin_usage),
    }
    for item in self.history
]
temporary = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
temporary.replace(self.state_file)
```

In `_load_state`, restore every history item as `PortfolioSnapshot`. Replace the broad `except Exception: pass` with:

```python
except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
    raise PortfolioStateError(f"Unable to load portfolio state {self.state_file}: {exc}") from exc
```

- [ ] **Step 5: Make daily drawdown derive from stored snapshots**

Replace the mutable daily-start logic with a UTC-date lookup:

```python
def daily_drawdown(self, current_nav: Decimal, timestamp: datetime | None = None) -> Decimal:
    current_time = timestamp or datetime.now(timezone.utc)
    same_day = [item for item in self.history if item.timestamp.date() == current_time.date()]
    reference = same_day[0].nav if same_day else current_nav
    if reference <= 0:
        return Decimal("0")
    return max(Decimal("0"), (reference - current_nav) / reference)
```

- [ ] **Step 6: Run portfolio tests and existing advisor tests**

Run:

```bash
.venv/bin/python -m pytest tests/test_advisor_portfolio.py tests/test_advisor.py -v
.venv/bin/python -m ruff check crypto_quant/advisor/portfolio_tracker.py tests/test_advisor_portfolio.py
```

Expected: portfolio tests and existing advisor tests pass. The only valid `position_pct` call shape after this task is `position_pct(symbol, prices)`.

- [ ] **Step 7: Record the local checkpoint without committing**

Run `git diff --stat` and save the output to the implementation log; do not stage or commit.

---

### Task 4: Explicit Advice Semantics and Portfolio Risk Veto

**Files:**
- Modify: `crypto_quant/advisor/signal_fusion.py`
- Create: `crypto_quant/advisor/risk_policy.py`
- Create: `tests/test_advisor_risk_policy.py`

**Interfaces:**
- Consumes: `TradingAdvice`, current allocation, portfolio drawdowns, data quality, and BTC/ETH daily return correlation.
- Produces: a final `TradingAdvice` that cannot violate data or portfolio risk limits.

- [ ] **Step 1: Write failing risk-veto tests**

```python
from datetime import datetime, timezone
from decimal import Decimal

from crypto_quant.advisor.config import AdvisorRiskConfig, PortfolioPolicyConfig
from crypto_quant.advisor.data_quality import QualityStatus
from crypto_quant.advisor.risk_policy import RiskContext, RiskPolicy
from crypto_quant.advisor.signal_fusion import AdviceAction, TradingAdvice


def increase(target: str = "0.25") -> TradingAdvice:
    return TradingAdvice(
        symbol="BTC/USDT",
        action=AdviceAction.INCREASE,
        confidence=Decimal("0.8"),
        target_position_pct=Decimal(target),
        reason="trend",
        trigger="4h and 1d uptrend",
        invalidation_conditions=["4h reversal"],
        valid_for_hours=72,
        risk_level="moderate",
        expected_scenarios=["trend continues"],
    )


def policy() -> RiskPolicy:
    return RiskPolicy(
        PortfolioPolicyConfig(Decimal("0.25"), Decimal("0.50")),
        AdvisorRiskConfig(Decimal("0.02"), Decimal("0.08"), Decimal("0.85")),
    )


def test_stale_data_vetoes_increase() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.10"),
        total_crypto_pct=Decimal("0.30"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        data_status=QualityStatus.STALE,
        max_pair_correlation=None,
    )
    result = policy().apply(increase(), context)
    assert result.action is AdviceAction.WATCH
    assert result.target_position_pct == Decimal("0.10")


def test_drawdown_breaker_only_allows_reduction() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.20"),
        total_crypto_pct=Decimal("0.40"),
        daily_drawdown_pct=Decimal("0.03"),
        max_drawdown_pct=Decimal("0.03"),
        data_status=QualityStatus.GOOD,
        max_pair_correlation=None,
    )
    result = policy().apply(increase(), context)
    assert result.action is AdviceAction.REDUCE
    assert result.target_position_pct == Decimal("0.10")


def test_total_crypto_limit_clamps_target() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.10"),
        total_crypto_pct=Decimal("0.45"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        data_status=QualityStatus.GOOD,
        max_pair_correlation=None,
    )
    result = policy().apply(increase(), context)
    assert result.target_position_pct == Decimal("0.15")


def test_high_correlation_vetoes_new_concentration() -> None:
    context = RiskContext(
        current_position_pct=Decimal("0.10"),
        total_crypto_pct=Decimal("0.30"),
        daily_drawdown_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        data_status=QualityStatus.GOOD,
        max_pair_correlation=Decimal("0.92"),
    )
    result = policy().apply(increase(), context)
    assert result.action is AdviceAction.HOLD
    assert result.target_position_pct == Decimal("0.10")
```

- [ ] **Step 2: Verify tests fail before the risk module exists**

Run: `.venv/bin/python -m pytest tests/test_advisor_risk_policy.py -v`

Expected: collection fails with `ModuleNotFoundError: crypto_quant.advisor.risk_policy`.

- [ ] **Step 3: Separate watch from hold in advice actions**

Change the enum to:

```python
class AdviceAction(Enum):
    WATCH = "观望"
    HOLD = "持有"
    MINOR_ADD = "小幅增加"
    REDUCE = "减仓"
    EXIT = "退出"
    INCREASE = "增加"
    NO_DATA = "数据不足"
```

Update fallback branches in `SignalFusionEngine`: use `WATCH` when `current_position_pct == 0`, and `HOLD` when the user already has a positive position. Do not change `REDUCE`, `EXIT`, `INCREASE`, or `MINOR_ADD` semantics.

- [ ] **Step 4: Implement the risk policy**

Create `crypto_quant/advisor/risk_policy.py`:

```python
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

from crypto_quant.advisor.config import AdvisorRiskConfig, PortfolioPolicyConfig
from crypto_quant.advisor.data_quality import QualityStatus
from crypto_quant.advisor.signal_fusion import AdviceAction, TradingAdvice


@dataclass(frozen=True, slots=True)
class RiskContext:
    current_position_pct: Decimal
    total_crypto_pct: Decimal
    daily_drawdown_pct: Decimal
    max_drawdown_pct: Decimal
    data_status: QualityStatus
    max_pair_correlation: Decimal | None


class RiskPolicy:
    def __init__(
        self,
        portfolio: PortfolioPolicyConfig,
        risk: AdvisorRiskConfig,
    ) -> None:
        self.portfolio = portfolio
        self.risk = risk

    def apply(self, advice: TradingAdvice, context: RiskContext) -> TradingAdvice:
        if context.data_status is not QualityStatus.GOOD:
            action = AdviceAction.HOLD if context.current_position_pct > 0 else AdviceAction.WATCH
            return replace(
                advice,
                action=action,
                target_position_pct=context.current_position_pct,
                confidence=Decimal("0"),
                reason=f"数据质量为 {context.data_status.value}，禁止增加风险敞口",
                risk_level="high",
            )

        breaker = (
            context.daily_drawdown_pct >= self.risk.max_daily_drawdown_pct
            or context.max_drawdown_pct >= self.risk.max_total_drawdown_pct
        )
        if breaker:
            target = context.current_position_pct / Decimal("2")
            action = AdviceAction.REDUCE if target > 0 else AdviceAction.WATCH
            return replace(
                advice,
                action=action,
                target_position_pct=target,
                reason="组合回撤达到熔断阈值，只允许降低风险敞口",
                risk_level="high",
            )

        if (
            context.max_pair_correlation is not None
            and context.max_pair_correlation > self.risk.max_return_correlation
            and advice.target_position_pct > context.current_position_pct
        ):
            action = AdviceAction.HOLD if context.current_position_pct > 0 else AdviceAction.WATCH
            return replace(
                advice,
                action=action,
                target_position_pct=context.current_position_pct,
                reason="BTC/ETH 日收益相关性过高，禁止继续集中加仓",
                risk_level="moderate",
            )

        other_crypto = max(
            Decimal("0"), context.total_crypto_pct - context.current_position_pct
        )
        available = max(Decimal("0"), self.portfolio.max_total_crypto_pct - other_crypto)
        target = min(
            advice.target_position_pct,
            self.portfolio.max_position_pct,
            available,
        )
        if target < advice.target_position_pct:
            if target > context.current_position_pct:
                action = AdviceAction.INCREASE
            elif context.current_position_pct > 0:
                action = AdviceAction.HOLD
            else:
                action = AdviceAction.WATCH
            return replace(
                advice,
                action=action,
                target_position_pct=target,
                reason=advice.reason + "；目标仓位已按组合上限收紧",
            )
        return advice
```

- [ ] **Step 5: Add deterministic daily-return correlation**

Add this function to `risk_policy.py` and test it with identical and inverse daily price series:

```python
from crypto_quant.data.models import KlineData


def return_correlation(
    left: list[KlineData],
    right: list[KlineData],
    *,
    lookback: int = 30,
) -> Decimal | None:
    count = min(len(left), len(right), lookback + 1)
    if count < 3:
        return None
    left_prices = [float(item.close) for item in left[-count:]]
    right_prices = [float(item.close) for item in right[-count:]]
    left_returns = [left_prices[i] / left_prices[i - 1] - 1 for i in range(1, count)]
    right_returns = [right_prices[i] / right_prices[i - 1] - 1 for i in range(1, count)]
    left_mean = sum(left_returns) / len(left_returns)
    right_mean = sum(right_returns) / len(right_returns)
    covariance = sum(
        (a - left_mean) * (b - right_mean)
        for a, b in zip(left_returns, right_returns, strict=True)
    )
    left_var = sum((value - left_mean) ** 2 for value in left_returns)
    right_var = sum((value - right_mean) ** 2 for value in right_returns)
    if left_var == 0 or right_var == 0:
        return None
    return Decimal(str(covariance / (left_var * right_var) ** 0.5))
```

Append these tests to `tests/test_advisor_risk_policy.py`:

```python
from datetime import timedelta

from crypto_quant.advisor.risk_policy import return_correlation
from crypto_quant.data.models import KlineData


def daily_bars(prices: list[str]) -> list[KlineData]:
    start = datetime(2026, 7, 1, tzinfo=timezone.utc)
    return [
        KlineData(
            timestamp=start + timedelta(days=index),
            symbol="BTC/USDT",
            exchange="TEST",
            interval="1d",
            open=Decimal(price),
            high=Decimal(price),
            low=Decimal(price),
            close=Decimal(price),
            volume=Decimal("1"),
        )
        for index, price in enumerate(prices)
    ]


def test_return_correlation_detects_same_and_inverse_returns() -> None:
    left = daily_bars(["100", "110", "104.5", "125.4"])
    same = daily_bars(["200", "220", "209", "250.8"])
    inverse = daily_bars(["100", "90", "94.5", "75.6"])
    same_value = return_correlation(left, same)
    inverse_value = return_correlation(left, inverse)
    assert same_value is not None and same_value > Decimal("0.99")
    assert inverse_value is not None and inverse_value < Decimal("-0.99")
```

- [ ] **Step 6: Run advice and risk tests**

Run:

```bash
.venv/bin/python -m pytest tests/test_advisor_risk_policy.py tests/test_advisor.py -v
.venv/bin/python -m ruff check crypto_quant/advisor/signal_fusion.py crypto_quant/advisor/risk_policy.py tests/test_advisor_risk_policy.py
```

Expected: all tests pass. Existing tests that expected the Chinese label `观望` for a positive position must now expect `持有`.

- [ ] **Step 7: Record the local checkpoint without committing**

Run `git diff --stat`; do not stage or commit.

---

### Task 5: Single-Batch Advisor Orchestration

**Files:**
- Modify: `crypto_quant/advisor/agent.py`
- Modify: `crypto_quant/advisor/market_state.py`
- Modify: `crypto_quant/advisor/daily_brief.py`
- Create: `tests/test_advisor_orchestration.py`

**Interfaces:**
- Consumes: `AgentConfig`, a market-data service exposing `klines` and `cross_check_usd`, and `PortfolioTracker`.
- Produces: `run_daily_cycle(now: datetime | None = None) -> DailyBrief` built from one validated market-data batch.

- [ ] **Step 1: Write a failing orchestration test with a fake market-data service**

```python
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_quant.advisor.agent import InvestmentAdvisorAgent
from crypto_quant.advisor.config import load_agent_config
from crypto_quant.advisor.portfolio_tracker import PortfolioTracker
from crypto_quant.data.models import KlineData


class FakeMarketData:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.calls: list[tuple[str, str, int]] = []
        self.reference_calls: list[str] = []

    async def klines(self, symbol: str, interval: str, limit: int) -> list[KlineData]:
        self.calls.append((symbol, interval, limit))
        step = {"1h": timedelta(hours=1), "4h": timedelta(hours=4), "1d": timedelta(days=1)}[interval]
        base = Decimal("60000") if symbol.startswith("BTC") else Decimal("3000")
        return [
            KlineData(
                timestamp=self.now - step * (limit - 1 - index),
                symbol=symbol,
                exchange="FIXTURE",
                interval=interval,
                open=base + index,
                high=base + index + 2,
                low=base + index - 2,
                close=base + index + 1,
                volume=Decimal("100"),
            )
            for index in range(limit)
        ]

    async def cross_check_usd(self, coin_id: str) -> dict[str, dict[str, str]]:
        self.reference_calls.append(coin_id)
        price = "60035" if coin_id == "bitcoin" else "3035"
        return {coin_id: {"usd": price}}


@pytest.mark.asyncio
async def test_daily_cycle_uses_real_bars_and_records_one_snapshot(tmp_path: Path) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    config = load_agent_config("config/agent.yaml")
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    tracker.set_cash(Decimal("100000"))
    fake = FakeMarketData(now)
    agent = InvestmentAdvisorAgent(config, market_data=fake, portfolio_tracker=tracker)

    brief = await agent.run_daily_cycle(now=now)

    assert len(fake.calls) == 6
    assert fake.reference_calls == ["bitcoin", "ethereum"]
    assert len(tracker.history) == 1
    assert {section.symbol for section in brief.symbol_sections} == {
        "BTC/USDT",
        "ETH/USDT",
    }
    assert all(section.data_quality == "good" for section in brief.symbol_sections)
    assert all(section.source_timestamp is not None for section in brief.symbol_sections)
```

- [ ] **Step 2: Run the orchestration test and verify it fails on the old API**

Run: `.venv/bin/python -m pytest tests/test_advisor_orchestration.py -v`

Expected: failure because `run_daily_cycle` has no `now` argument and the brief lacks quality/source fields.

- [ ] **Step 3: Inject all configuration into the engines**

In `InvestmentAdvisorAgent.__init__`, construct `MarketStateEngine`, `SignalFusionEngine`, `MarketDataValidator`, and `RiskPolicy` exclusively from `AgentConfig`. Remove the duplicate `AgentConfig` class from `agent.py`.

Use these exact constructor mappings:

```python
from dataclasses import asdict

self.market_engine = MarketStateEngine(**asdict(config.market_state))
self.fusion_engine = SignalFusionEngine(
    max_position_pct=config.portfolio.max_position_pct,
    max_total_crypto_pct=config.portfolio.max_total_crypto_pct,
    **asdict(config.signal_fusion),
)
self.data_validator = MarketDataValidator(config.data_quality)
self.risk_policy = RiskPolicy(config.portfolio, config.risk)
```

- [ ] **Step 4: Fetch all symbol/interval combinations concurrently and validate once**

Replace `_fetch_all_data` with a method returning validated `MarketSeries` objects:

```python
async def _fetch_all_data(
    self,
    now: datetime,
) -> dict[str, dict[str, MarketSeries]]:
    async def fetch(
        symbol: str,
        interval: str,
    ) -> tuple[str, str, list[KlineData], tuple[str, ...]]:
        limit = self.config.data_quality.required_bars[interval]
        try:
            bars = await self.market_data.klines(symbol, interval, limit)
        except Exception:
            bars = []
            return symbol, interval, bars, ("fetch_error",)
        return symbol, interval, bars, ()

    results = await asyncio.gather(
        *(
            fetch(symbol, interval)
            for symbol in self.config.symbols
            for interval in self.config.intervals
        )
    )
    batch: dict[str, dict[str, MarketSeries]] = {
        symbol: {} for symbol in self.config.symbols
    }
    for symbol, interval, bars, issue_codes in results:
        batch[symbol][interval] = self.data_validator.validate(
            symbol,
            interval,
            bars,
            now=now,
            extra_issue_codes=issue_codes,
        )
    for symbol in self.config.symbols:
        coin_id = coin_id_from_symbol(symbol)
        reference_price: Decimal | None = None
        if coin_id is not None:
            try:
                payload = await self.market_data.cross_check_usd(coin_id)
                row = payload.get(coin_id) if payload else None
                if row and row.get("usd") is not None:
                    reference_price = Decimal(str(row["usd"]))
            except Exception:
                reference_price = None
        batch[symbol]["1h"] = self.data_validator.apply_reference_price(
            batch[symbol]["1h"], reference_price
        )
    return batch
```

Import `coin_id_from_symbol` from `crypto_quant.data.rest`. A missing independent source keeps the primary data usable but adds `cross_check_unavailable` to quality issues; a deviation above the configured threshold changes status to `CONFLICTED` and therefore vetoes any increase.

- [ ] **Step 5: Pass the same real bars through state, advice, valuation, and risk**

For each symbol, extract:

```python
series_1h = batch[symbol]["1h"]
series_4h = batch[symbol]["4h"]
series_1d = batch[symbol]["1d"]
bars_1h = list(series_1h.bars)
bars_4h = list(series_4h.bars)
bars_1d = list(series_1d.bars)
```

If any series is not `GOOD`, create the existing insufficient-data market state and `NO_DATA`/watch result. Otherwise call `MarketStateEngine.analyze` and pass all three real bar lists to `SignalFusionEngine.generate_advice`.

Build current prices from `series_1h.latest_price`, call `portfolio.record_snapshot(prices, now)` exactly once, and calculate every position ratio with `portfolio.position_pct(symbol, prices)`.

Compute BTC/ETH correlation from good 1d series, then apply `RiskPolicy` to every candidate advice using one portfolio snapshot. Do not refetch bars inside `_generate_advice`.

- [ ] **Step 6: Add quality and source fields to each symbol brief**

Extend `SymbolBrief` with:

```python
data_quality: str
source: str
source_timestamp: datetime | None
```

Change the generator signature to:

```python
def generate(
    self,
    portfolio_advice: PortfolioAdvice,
    market_states: MultiSymbolState,
    portfolio_stats: PortfolioBrief,
    market_series: dict[str, dict[str, MarketSeries]],
) -> DailyBrief:
```

Make `DailyBriefGenerator.generate` receive the validated batch and populate these fields from each symbol's 1h series. Update Markdown rendering so each symbol shows a single line such as:

```text
数据：good · FIXTURE · 2026-07-13 00:00 UTC
```

- [ ] **Step 7: Run orchestration and full advisor tests**

Run:

```bash
.venv/bin/python -m pytest tests/test_advisor_orchestration.py tests/test_advisor.py -v
.venv/bin/python -m ruff check crypto_quant/advisor tests/test_advisor_orchestration.py
```

Expected: one six-call batch, one NAV snapshot, real bars passed to advice, and all tests pass.

- [ ] **Step 8: Record the local checkpoint without committing**

Run `git diff --stat`; do not stage or commit.

---

### Task 6: Auditable Reports and Safe CLI

**Files:**
- Create: `crypto_quant/advisor/audit.py`
- Modify: `crypto_quant/advisor/daily_brief.py`
- Modify: `crypto_quant/advisor/agent.py`
- Modify: `main_agent.py`
- Modify: `README.md`
- Create: `tests/test_advisor_audit.py`
- Create: `tests/test_advisor_cli.py`

**Interfaces:**
- Consumes: final structured `DailyBrief` plus run/config metadata.
- Produces: one JSONL audit event per successful run and local Markdown/JSON CLI output.

- [ ] **Step 1: Write failing audit tests**

```python
import json
from datetime import datetime, timezone
from pathlib import Path

from crypto_quant.advisor.audit import AuditWriter


def test_audit_writer_appends_versioned_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "advisor-runs.jsonl"
    writer = AuditWriter(path)
    writer.append(
        {
            "analysis_run_id": "run-1",
            "as_of": datetime(2026, 7, 13, tzinfo=timezone.utc),
            "rule_version": "advisor-v1",
            "action": "观望",
        }
    )
    row = json.loads(path.read_text(encoding="utf-8").strip())
    assert row["analysis_run_id"] == "run-1"
    assert row["as_of"] == "2026-07-13T00:00:00+00:00"
    assert row["rule_version"] == "advisor-v1"
```

- [ ] **Step 2: Verify the audit test fails because the module is absent**

Run: `.venv/bin/python -m pytest tests/test_advisor_audit.py -v`

Expected: collection fails with `ModuleNotFoundError: crypto_quant.advisor.audit`.

- [ ] **Step 3: Implement append-only JSONL audit writing**

Create `crypto_quant/advisor/audit.py`:

```python
from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any


def _json_default(value: Any) -> str:
    if isinstance(value, (datetime, Decimal)):
        return str(value) if isinstance(value, Decimal) else value.isoformat()
    raise TypeError(f"Unsupported audit value: {type(value).__name__}")


class AuditWriter:
    def __init__(self, path: Path) -> None:
        self.path = path

    def append(self, event: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, ensure_ascii=False, sort_keys=True, default=_json_default)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
```

- [ ] **Step 4: Add run identity and rule version to the structured brief**

Extend `DailyBrief` with:

```python
analysis_run_id: str
rule_version: str
```

Extend the Task 5 generator signature with keyword-only metadata:

```python
def generate(
    self,
    portfolio_advice: PortfolioAdvice,
    market_states: MultiSymbolState,
    portfolio_stats: PortfolioBrief,
    market_series: dict[str, dict[str, MarketSeries]],
    *,
    analysis_run_id: str,
    rule_version: str,
) -> DailyBrief:
```

In `run_daily_cycle`, generate `analysis_run_id = uuid.uuid4().hex`, pass it through `DailyBriefGenerator.generate`, and append an audit event only after the brief is fully built. The event must contain:

```python
{
    "analysis_run_id": brief.analysis_run_id,
    "as_of": brief.timestamp,
    "rule_version": brief.rule_version,
    "portfolio_nav": brief.portfolio_section.total_nav,
    "crypto_ratio": brief.portfolio_section.crypto_ratio,
    "risk_level": brief.risk_section.overall_risk_level,
    "symbols": [
        {
            "symbol": item.symbol,
            "action": item.advice_action,
            "current_position_pct": item.current_position,
            "target_position_pct": item.target_position,
            "data_quality": item.data_quality,
            "source_timestamp": item.source_timestamp,
        }
        for item in brief.symbol_sections
    ],
    "input_summary": [
        {
            "symbol": item.symbol,
            "data_quality": item.data_quality,
            "source": item.source,
            "source_timestamp": item.source_timestamp,
            "latest_price": item.price,
        }
        for item in brief.symbol_sections
    ],
}
```

Inject `AuditWriter((state_dir or Path("state")) / "advisor-runs.jsonl")` into the agent constructor, with an optional override for tests.

- [ ] **Step 5: Make JSON CLI output preserve the advice contract**

Create a pure helper in `main_agent.py`:

```python
def brief_to_dict(brief: DailyBrief) -> dict[str, Any]:
    return {
        "analysis_run_id": brief.analysis_run_id,
        "rule_version": brief.rule_version,
        "timestamp": brief.timestamp.isoformat(),
        "market_summary": brief.market_summary,
        "symbols": [
            {
                "symbol": item.symbol,
                "price": str(item.price),
                "market_state": item.market_state,
                "action": item.advice_action,
                "confidence": str(item.advice_confidence),
                "current_position_pct": str(item.current_position),
                "target_position_pct": str(item.target_position),
                "valid_until": item.valid_until.isoformat(),
                "reason": item.reason,
                "invalidation_conditions": item.invalidation,
                "data_quality": item.data_quality,
                "source": item.source,
                "source_timestamp": (
                    item.source_timestamp.isoformat() if item.source_timestamp else None
                ),
            }
            for item in brief.symbol_sections
        ],
        "risk": {
            "level": brief.risk_section.overall_risk_level,
            "warnings": brief.risk_section.active_warnings,
            "data_quality_issues": brief.risk_section.data_quality_issues,
        },
        "action_summary": brief.action_summary,
    }
```

Use this helper for `--format json`. Keep position updates manual and local. Do not add account-connect, API-key, order, or execution flags.

- [ ] **Step 6: Add CLI tests including the no-execution boundary**

In `tests/test_advisor_cli.py`, test `brief_to_dict` with this fixed brief and add the source-boundary check:

```python
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from main_agent import brief_to_dict


def test_brief_to_dict_preserves_action_contract() -> None:
    timestamp = datetime(2026, 7, 13, tzinfo=timezone.utc)
    symbol = SimpleNamespace(
        symbol="BTC/USDT",
        price=Decimal("60000"),
        market_state="震荡整理",
        advice_action="观望",
        advice_confidence=Decimal("0.62"),
        current_position=Decimal("0.10"),
        target_position=Decimal("0.10"),
        valid_until=timestamp,
        reason="等待高周期确认",
        invalidation=["4h 有效突破"],
        data_quality="good",
        source="FIXTURE",
        source_timestamp=timestamp,
    )
    brief = SimpleNamespace(
        analysis_run_id="run-1",
        rule_version="advisor-v1",
        timestamp=timestamp,
        market_summary="中性",
        symbol_sections=[symbol],
        risk_section=SimpleNamespace(
            overall_risk_level="moderate",
            active_warnings=[],
            data_quality_issues=[],
        ),
        action_summary="保持观望",
    )
    payload = brief_to_dict(brief)
    assert payload["analysis_run_id"] == "run-1"
    assert payload["symbols"][0]["action"] == "观望"
    assert payload["symbols"][0]["current_position_pct"] == "0.10"
    assert payload["symbols"][0]["source_timestamp"] == timestamp.isoformat()


def test_advisor_package_has_no_execution_imports() -> None:
    files = Path("crypto_quant/advisor").glob("*.py")
    source = "\n".join(path.read_text(encoding="utf-8") for path in files)
    assert "crypto_quant.execution" not in source
    assert "submit_live_order" not in source
    assert "BINANCE_API_SECRET" not in source
```

- [ ] **Step 7: Document the exact read-only workflow**

Add a `Read-Only Investment Advisor` section to `README.md` with these commands:

```bash
.venv/bin/python main_agent.py cash 100000
.venv/bin/python main_agent.py position add BTC/USDT 0.25 60000
.venv/bin/python main_agent.py position list
.venv/bin/python main_agent.py check BTC/USDT
.venv/bin/python main_agent.py brief --format markdown --output state/latest-brief.md
.venv/bin/python main_agent.py brief --format json --output state/latest-brief.json
```

State explicitly that the advisor reads public market data only, positions are manual, and it cannot place trades.

- [ ] **Step 8: Run the complete Phase 1 verification suite**

Run:

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check .
.venv/bin/python -m mypy crypto_quant
.venv/bin/python main_agent.py --help
.venv/bin/python main_agent.py position --help
rg -n "crypto_quant\.execution|submit_live_order|BINANCE_API_SECRET|withdraw" crypto_quant/advisor main_agent.py
```

Expected:

- All tests pass.
- Ruff and mypy report no errors.
- Both help commands exit zero.
- The final `rg` command returns no matches.

- [ ] **Step 9: Run a public-data smoke test only if network access is available**

Run:

```bash
.venv/bin/python main_agent.py check BTC/USDT
.venv/bin/python main_agent.py brief --format markdown --output state/latest-brief.md
```

Expected: both commands exit zero, the brief contains BTC and ETH sections, every source timestamp is visible, and exactly one audit line is appended for the daily brief. If public endpoints are unavailable, record the network error and rely on the deterministic fake-market integration test; do not weaken the data-quality gate.

- [ ] **Step 10: Prepare the unified review, without committing**

Run:

```bash
git status --short
git diff --check
git diff --stat
```

Expected: only the approved design, plan, advisor implementation, tests, configuration, and README changes are present. Do not stage, commit, or push. Present the verification evidence and diff summary to the user for approval of one unified commit.

## Phase 1 Completion Gate

Phase 1 is complete only when all of the following are true:

- Configuration tests prove every declared engine setting is used.
- Data quality prevents increases on stale, malformed, duplicate, or insufficient series.
- Portfolio ratios use current prices and NAV history survives restart.
- The agent fetches six series once per cycle and passes those same bars through every calculation.
- Risk policy clamps single-symbol and total allocation, enforces drawdown breakers, and blocks correlated concentration.
- Markdown and JSON contain action, current/target allocation, validity, invalidation, quality, source, and timestamps.
- Each successful daily cycle appends one versioned JSONL audit record.
- The advisor source tree contains no execution imports, secrets, or order submission paths.
- Full deterministic tests, Ruff, mypy, and CLI help checks pass.
- No commit or push occurs until the user approves the unified submission.

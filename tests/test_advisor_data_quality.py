from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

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
        "BTC/USDT", "1h", [bar(0), bar(2), bar(1)], now=NOW
    )
    assert result.status is QualityStatus.GOOD
    assert result.bars == (bar(2), bar(1), bar(0))
    assert result.latest_price == Decimal("100")
    assert result.source_timestamp == NOW


def test_stale_series_is_not_usable_for_increase() -> None:
    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [bar(6), bar(5), bar(4)], now=NOW
    )
    assert result.status is QualityStatus.STALE
    assert "stale" in result.issue_codes
    assert result.allows_increase is False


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
    result = validator.validate(
        "BTC/USDT", "1h", [bar(2), bar(1), bar(0)], now=NOW
    )
    result = validator.apply_reference_price(result, Decimal("110"))
    assert result.status is QualityStatus.CONFLICTED
    assert "cross_source_deviation" in result.issue_codes
    assert result.allows_increase is False


@pytest.mark.parametrize("non_finite", ["NaN", "Infinity"])
def test_non_finite_latest_price_is_rejected_by_cross_check(
    non_finite: str,
) -> None:
    validator = MarketDataValidator(CONFIG)
    invalid_latest = replace(bar(0), close=Decimal(non_finite))
    series = validator.validate(
        "BTC/USDT", "1h", [bar(2), bar(1), invalid_latest], now=NOW
    )

    result = validator.apply_reference_price(series, Decimal("100"))

    assert result.status is QualityStatus.CONFLICTED
    assert "invalid_ohlc" in result.issue_codes
    assert "invalid_latest_price" in result.issue_codes
    assert result.allows_increase is False


@pytest.mark.parametrize("non_finite", ["NaN", "Infinity"])
def test_non_finite_reference_price_is_conflicted(non_finite: str) -> None:
    validator = MarketDataValidator(CONFIG)
    series = validator.validate(
        "BTC/USDT", "1h", [bar(2), bar(1), bar(0)], now=NOW
    )

    result = validator.apply_reference_price(series, Decimal(non_finite))

    assert result.status is QualityStatus.CONFLICTED
    assert "invalid_reference_price" in result.issue_codes
    assert result.allows_increase is False


def test_mixed_naive_and_aware_timestamps_are_conflicted_without_crashing() -> None:
    naive_latest = replace(bar(0), timestamp=NOW.replace(tzinfo=None))

    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [naive_latest, bar(2), bar(1)], now=NOW
    )

    assert result.bars == (bar(2), bar(1), naive_latest)
    assert result.status is QualityStatus.CONFLICTED
    assert "naive_timestamp" in result.issue_codes
    assert "stale" not in result.issue_codes
    assert result.allows_increase is False


def test_naive_and_aware_same_utc_instant_are_duplicate() -> None:
    aware = bar(0)
    naive = replace(aware, timestamp=aware.timestamp.replace(tzinfo=None))

    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [bar(1), aware, naive], now=NOW
    )

    assert result.status is QualityStatus.CONFLICTED
    assert "naive_timestamp" in result.issue_codes
    assert "duplicate_timestamp" in result.issue_codes
    assert result.allows_increase is False


@pytest.mark.parametrize("non_finite", ["NaN", "Infinity"])
def test_non_finite_ohlcv_is_conflicted(non_finite: str) -> None:
    value = Decimal(non_finite)
    invalid = KlineData(
        timestamp=NOW,
        symbol="BTC/USDT",
        exchange="TEST",
        interval="1h",
        open=value,
        high=value,
        low=value,
        close=value,
        volume=value,
    )

    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [bar(2), bar(1), invalid], now=NOW
    )

    assert result.status is QualityStatus.CONFLICTED
    assert "invalid_ohlc" in result.issue_codes
    assert result.allows_increase is False


def test_insufficient_series_does_not_allow_increase() -> None:
    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [bar(0)], now=NOW
    )

    assert result.status is QualityStatus.INSUFFICIENT
    assert result.allows_increase is False


def test_internal_interval_gap_is_conflicted() -> None:
    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [bar(3), bar(1), bar(0)], now=NOW
    )

    assert result.status is QualityStatus.CONFLICTED
    assert "interval_gap" in result.issue_codes


def test_future_timestamp_is_conflicted() -> None:
    future = replace(bar(0), timestamp=NOW + timedelta(minutes=10))
    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [bar(2), bar(1), future], now=NOW
    )

    assert result.status is QualityStatus.CONFLICTED
    assert "future_timestamp" in result.issue_codes


@pytest.mark.parametrize(
    ("changed_bar", "issue_code"),
    [
        (replace(bar(0), symbol="ETH/USDT"), "symbol_mismatch"),
        (replace(bar(0), interval="4h"), "interval_mismatch"),
    ],
)
def test_metadata_mismatch_does_not_allow_increase(
    changed_bar: KlineData,
    issue_code: str,
) -> None:
    result = MarketDataValidator(CONFIG).validate(
        "BTC/USDT", "1h", [bar(2), bar(1), changed_bar], now=NOW
    )

    assert result.status is QualityStatus.CONFLICTED
    assert issue_code in result.issue_codes
    assert result.allows_increase is False

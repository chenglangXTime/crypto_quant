from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from crypto_quant.advisor.valuation_quotes import (
    PublicValuationQuoteService,
    QuoteQuality,
)
from crypto_quant.data.rest import MarketSnapshot


NOW = datetime(2026, 7, 14, 8, 0, tzinfo=timezone.utc)


def snapshot(symbol: str, price: str, timestamp: datetime) -> MarketSnapshot:
    value = Decimal(price)
    return MarketSnapshot(
        timestamp=timestamp,
        symbol=symbol,
        exchange="BINANCE",
        last_price=value,
        bid_price=value,
        ask_price=value,
        volume_24h=Decimal("0"),
        quote_volume_24h=Decimal("0"),
        price_change_pct_24h=Decimal("0"),
        source="public-test-fixture",
    )


class FakeExchange:
    def __init__(self, rows: dict[str, MarketSnapshot | BaseException]) -> None:
        self.rows = rows

    async def snapshot(self, symbol: str) -> MarketSnapshot:
        row = self.rows[symbol]
        if isinstance(row, BaseException):
            raise row
        return row


class FailingExchange:
    async def snapshot(self, symbol: str) -> MarketSnapshot:
        raise RuntimeError(f"unavailable: {symbol}")


class FakeCoinGecko:
    def __init__(self, rows: dict[str, dict[str, object]]) -> None:
        self.rows = rows
        self.calls: list[tuple[list[str], str]] = []

    async def simple_price(
        self,
        ids: list[str],
        vs_currency: str = "usd",
    ) -> dict[str, dict[str, object]]:
        self.calls.append((list(ids), vs_currency))
        return self.rows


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
        clock=lambda: NOW,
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
        clock=lambda: NOW,
    )

    quote = (await service.fetch(("HYPE/USDT",), as_of=NOW)).quotes["HYPE/USDT"]

    assert quote.quality is QuoteQuality.SINGLE_SOURCE
    assert quote.usable is True
    assert quote.issue_codes == ("exchange_unavailable",)


def make_service(
    exchange_price: str | None,
    gecko_price: float | None,
    age_minutes: int,
) -> PublicValuationQuoteService:
    timestamp = NOW - timedelta(minutes=age_minutes)
    exchange_rows: dict[str, MarketSnapshot | BaseException] = {
        "HYPE/USDT": (
            snapshot("HYPE/USDT", exchange_price, timestamp)
            if exchange_price is not None
            else RuntimeError("unavailable")
        )
    }
    gecko_rows = (
        {
            "hyperliquid": {
                "usd": gecko_price,
                "last_updated_at": int(timestamp.timestamp()),
            }
        }
        if gecko_price is not None
        else {}
    )
    return PublicValuationQuoteService(
        exchange=FakeExchange(exchange_rows),
        coingecko=FakeCoinGecko(gecko_rows),
        coin_id_by_symbol={"HYPE/USDT": "hyperliquid"},
        max_age=timedelta(minutes=30),
        max_deviation=Decimal("0.02"),
        clock=lambda: NOW,
    )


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


@pytest.mark.asyncio
async def test_reference_source_is_one_sorted_deduplicated_batch() -> None:
    gecko = FakeCoinGecko(
        {
            "aave": {"usd": 100, "last_updated_at": int(NOW.timestamp())},
            "hyperliquid": {"usd": 50, "last_updated_at": int(NOW.timestamp())},
        }
    )
    service = PublicValuationQuoteService(
        exchange=FailingExchange(),
        coingecko=gecko,
        coin_id_by_symbol={"HYPE/USDT": "hyperliquid", "AAVE/USDT": "aave"},
        max_age=timedelta(minutes=30),
        max_deviation=Decimal("0.02"),
        clock=lambda: NOW,
    )

    batch = await service.fetch(
        ("HYPE/USDT", "AAVE/USDT", "HYPE/USDT"),
        as_of=NOW,
    )

    assert gecko.calls == [(["aave", "hyperliquid"], "usd")]
    assert tuple(batch.quotes) == ("AAVE/USDT", "HYPE/USDT")


@pytest.mark.asyncio
async def test_fetch_rejects_naive_cycle_time() -> None:
    service = make_service("100", 100, 0)

    with pytest.raises(ValueError, match="timezone-aware"):
        await service.fetch(("HYPE/USDT",), as_of=NOW.replace(tzinfo=None))


@pytest.mark.asyncio
async def test_invalid_reference_timestamp_does_not_escape() -> None:
    gecko = FakeCoinGecko({"hyperliquid": {"usd": 100, "last_updated_at": "bad"}})
    service = PublicValuationQuoteService(
        exchange=FailingExchange(),
        coingecko=gecko,
        coin_id_by_symbol={"HYPE/USDT": "hyperliquid"},
        max_age=timedelta(minutes=30),
        max_deviation=Decimal("0.02"),
        clock=lambda: NOW,
    )

    quote = (await service.fetch(("HYPE/USDT",), as_of=NOW)).quotes["HYPE/USDT"]

    assert quote.quality is QuoteQuality.INVALID
    assert quote.issue_codes == ("exchange_unavailable", "invalid_timestamp")


@pytest.mark.asyncio
async def test_source_update_during_request_is_not_a_future_timestamp() -> None:
    received_at = NOW + timedelta(seconds=10)
    source_time = NOW + timedelta(seconds=5)
    service = PublicValuationQuoteService(
        exchange=FailingExchange(),
        coingecko=FakeCoinGecko(
            {
                "hyperliquid": {
                    "usd": 100,
                    "last_updated_at": int(source_time.timestamp()),
                }
            }
        ),
        coin_id_by_symbol={"HYPE/USDT": "hyperliquid"},
        max_age=timedelta(minutes=30),
        max_deviation=Decimal("0.02"),
        clock=lambda: received_at,
    )

    quote = (await service.fetch(("HYPE/USDT",), as_of=NOW)).quotes[
        "HYPE/USDT"
    ]

    assert quote.quality is QuoteQuality.SINGLE_SOURCE
    assert quote.source_timestamp == source_time
    assert quote.retrieved_at == received_at
    assert "future_timestamp" not in quote.issue_codes


@pytest.mark.asyncio
async def test_source_timestamp_after_retrieval_remains_invalid() -> None:
    received_at = NOW + timedelta(seconds=10)
    source_time = received_at + timedelta(seconds=1)
    service = PublicValuationQuoteService(
        exchange=FailingExchange(),
        coingecko=FakeCoinGecko(
            {
                "hyperliquid": {
                    "usd": 100,
                    "last_updated_at": int(source_time.timestamp()),
                }
            }
        ),
        coin_id_by_symbol={"HYPE/USDT": "hyperliquid"},
        max_age=timedelta(minutes=30),
        max_deviation=Decimal("0.02"),
        clock=lambda: received_at,
    )

    quote = (await service.fetch(("HYPE/USDT",), as_of=NOW)).quotes[
        "HYPE/USDT"
    ]

    assert quote.quality is QuoteQuality.INVALID
    assert quote.price is None
    assert quote.issue_codes == ("exchange_unavailable", "future_timestamp")

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest

from crypto_quant.advisor_validation.errors import (
    DataFailureCode,
    ValidationError,
)
from crypto_quant.advisor_validation.history_data import (
    BINANCE_MAINTENANCE_EXCLUSIONS,
    BinanceHistoricalKlineSource,
    DatasetCandidate,
    DatasetStore,
    HistoricalDatasetFetcher,
)
from crypto_quant.data.models import KlineData


UTC = timezone.utc
SHANGHAI = ZoneInfo("Asia/Shanghai")


class FakeJsonClient:
    def __init__(self, payload: object) -> None:
        self.payload = payload
        self.urls: list[str] = []

    async def get_json(
        self,
        url: str,
        headers: dict[str, str] | None = None,
    ) -> object:
        del headers
        self.urls.append(url)
        return self.payload


class FakeHistoricalSource:
    def __init__(
        self,
        rows: dict[str, tuple[KlineData, ...]],
        *,
        page_size: int = 1000,
        failures: int = 0,
    ) -> None:
        self.rows = rows
        self.page_size = page_size
        self.failures = failures
        self.calls: list[tuple[str, int, int, int]] = []

    async def fetch_page(
        self,
        *,
        symbol: str,
        start_ms: int,
        end_ms: int,
        limit: int = 1000,
    ) -> tuple[KlineData, ...]:
        self.calls.append((symbol, start_ms, end_ms, limit))
        if self.failures:
            self.failures -= 1
            raise RuntimeError("temporary public endpoint failure")
        selected = tuple(
            row
            for row in self.rows[symbol]
            if start_ms <= int(row.timestamp.timestamp() * 1000) <= end_ms
        )
        return selected[: self.page_size]


def _hourly_rows(start: datetime, count: int) -> dict[str, tuple[KlineData, ...]]:
    result: dict[str, tuple[KlineData, ...]] = {}
    for symbol, base in (("BTC/USDT", Decimal("100")), ("ETH/USDT", Decimal("10"))):
        result[symbol] = tuple(
            KlineData(
                timestamp=start + timedelta(hours=index),
                symbol=symbol,
                exchange="BINANCE_DATA",
                interval="1h",
                open=base + index,
                high=base + index + 2,
                low=base + index - 1,
                close=base + index + 1,
                volume=Decimal("100"),
            )
            for index in range(count)
        )
    return result


@pytest.mark.asyncio
async def test_binance_source_uses_only_public_read_only_kline_endpoint() -> None:
    payload = [[0, "100", "102", "99", "101", "10", 3_599_999]]
    client = FakeJsonClient(payload)

    rows = await BinanceHistoricalKlineSource(client=client).fetch_page(
        symbol="BTC/USDT",
        start_ms=0,
        end_ms=3_599_999,
    )

    parsed = urlparse(client.urls[0])
    query = parse_qs(parsed.query)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == (
        "https://data-api.binance.vision/api/v3/klines"
    )
    assert query == {
        "symbol": ["BTCUSDT"],
        "interval": ["1h"],
        "startTime": ["0"],
        "endTime": ["3599999"],
        "limit": ["1000"],
    }
    assert rows[0].timestamp == datetime(1970, 1, 1, tzinfo=UTC)
    assert rows[0].exchange == "BINANCE_DATA"


@pytest.mark.asyncio
async def test_fetcher_excludes_incomplete_latest_shanghai_day(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 15, 10, 30, tzinfo=SHANGHAI)
    scored_start = datetime(2026, 7, 13, 16, tzinfo=UTC)
    source = FakeHistoricalSource(_hourly_rows(scored_start, 25), page_size=7)

    dataset = await HistoricalDatasetFetcher(
        source,
        DatasetStore(tmp_path),
        retry_delays=(0, 0, 0),
    ).fetch(start=date(2026, 7, 14), end="latest", now=now)

    assert dataset.manifest.scored_start == scored_start
    assert dataset.manifest.cutoff == datetime(2026, 7, 14, 16, tzinfo=UTC)
    assert all(
        partition.last_open + timedelta(hours=1) <= dataset.manifest.cutoff
        for partition in dataset.manifest.partitions
    )
    assert all(call[3] == 1000 for call in source.calls)
    assert [call[0] for call in source.calls[:4]] == ["BTC/USDT"] * 4


@pytest.mark.asyncio
async def test_fetcher_retries_each_page_at_most_three_times(tmp_path: Path) -> None:
    start = datetime(2026, 7, 13, 16, tzinfo=UTC)
    source = FakeHistoricalSource(_hourly_rows(start, 24), failures=2)

    dataset = await HistoricalDatasetFetcher(
        source,
        DatasetStore(tmp_path),
        retry_delays=(0, 0, 0),
    ).fetch(
        start=date(2026, 7, 14),
        end="latest",
        now=datetime(2026, 7, 15, 8, tzinfo=SHANGHAI),
    )

    assert dataset.manifest.partitions
    assert [call[0] for call in source.calls[:3]] == ["BTC/USDT"] * 3


@pytest.mark.asyncio
async def test_fetcher_promotes_only_verified_synchronous_maintenance_gaps(
    tmp_path: Path,
) -> None:
    start = datetime(2019, 3, 11, 16, tzinfo=UTC)
    rows = _hourly_rows(start, 24)
    excluded = frozenset(
        instant
        for instant in BINANCE_MAINTENANCE_EXCLUSIONS
        if start <= instant < start + timedelta(hours=24)
    )
    source = FakeHistoricalSource(
        {
            symbol: tuple(row for row in symbol_rows if row.timestamp not in excluded)
            for symbol, symbol_rows in rows.items()
        }
    )

    dataset = await HistoricalDatasetFetcher(
        source,
        DatasetStore(tmp_path),
        retry_delays=(0, 0, 0),
    ).fetch(
        start=date(2019, 3, 12),
        end=date(2019, 3, 13),
        now=datetime(2026, 7, 15, tzinfo=UTC),
    )

    assert set(dataset.manifest.maintenance_exclusions) == excluded
    assert sum(partition.gap_count for partition in dataset.manifest.partitions) == 12


@pytest.mark.asyncio
async def test_failed_fetch_never_replaces_existing_latest(tmp_path: Path) -> None:
    old_start = datetime(2025, 1, 1, tzinfo=UTC)
    old_rows = _hourly_rows(old_start, 3)
    store = DatasetStore(tmp_path)
    existing = store.promote(
        DatasetCandidate(
            source="BINANCE_DATA",
            retrieved_at=datetime(2026, 7, 15, tzinfo=UTC),
            scored_start=old_start,
            cutoff=old_start + timedelta(hours=3),
            bars_by_symbol=old_rows,
        )
    )
    source = FakeHistoricalSource(_hourly_rows(old_start, 3), failures=20)

    with pytest.raises(ValidationError) as caught:
        await HistoricalDatasetFetcher(
            source,
            store,
            retry_delays=(0, 0, 0),
        ).fetch(
            start=date(2026, 7, 14),
            end="latest",
            now=datetime(2026, 7, 15, 8, tzinfo=SHANGHAI),
        )

    assert caught.value.code is DataFailureCode.DOWNLOAD_FAILED
    assert store.resolve("latest").manifest.dataset_id == existing.manifest.dataset_id
    assert len(source.calls) == 3

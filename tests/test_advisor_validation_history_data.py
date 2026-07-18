from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_quant.advisor_validation.errors import (
    DataFailureCode,
    ValidationError,
)
from crypto_quant.advisor_validation.history_data import (
    BINANCE_MAINTENANCE_EXCLUSIONS,
    DATASET_SCHEMA_VERSION,
    DatasetCandidate,
    DatasetStore,
)
from crypto_quant.data.models import KlineData


UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)


def _bars(symbol: str) -> tuple[KlineData, ...]:
    base = Decimal("100") if symbol == "BTC/USDT" else Decimal("10")
    return tuple(
        KlineData(
            timestamp=START + timedelta(hours=index),
            symbol=symbol,
            exchange="BINANCE_DATA",
            interval="1h",
            open=base + index,
            high=base + index + Decimal("2"),
            low=base + index - Decimal("1"),
            close=base + index + Decimal("1"),
            volume=Decimal("100.50") + index,
        )
        for index in range(3)
    )


def _candidate(
    *,
    retrieved_at: datetime = datetime(2026, 7, 15, tzinfo=UTC),
    btc: tuple[KlineData, ...] | None = None,
    eth: tuple[KlineData, ...] | None = None,
) -> DatasetCandidate:
    return DatasetCandidate(
        source="BINANCE_DATA",
        retrieved_at=retrieved_at,
        scored_start=START,
        cutoff=START + timedelta(hours=3),
        bars_by_symbol={
            "BTC/USDT": btc if btc is not None else _bars("BTC/USDT"),
            "ETH/USDT": eth if eth is not None else _bars("ETH/USDT"),
        },
    )


def test_promote_builds_deterministic_manifest_and_loads_bars(
    tmp_path: Path,
) -> None:
    store = DatasetStore(tmp_path)

    dataset = store.promote(_candidate())
    resolved = store.resolve("latest")

    assert dataset.manifest.schema_version == DATASET_SCHEMA_VERSION
    assert resolved.manifest == dataset.manifest
    assert len(dataset.manifest.dataset_id) == 64
    assert len(dataset.manifest.partitions) == 2
    assert {partition.path for partition in dataset.manifest.partitions} == {
        "BTCUSDT-1h-2025.jsonl",
        "ETHUSDT-1h-2025.jsonl",
    }
    assert all(partition.row_count == 3 for partition in dataset.manifest.partitions)
    assert all(partition.gap_count == 0 for partition in dataset.manifest.partitions)
    assert dataset.load_bars("BTC/USDT") == _bars("BTC/USDT")


def test_dataset_id_excludes_retrieval_time(tmp_path: Path) -> None:
    store = DatasetStore(tmp_path)
    first = store.promote(_candidate())
    second = store.promote(
        _candidate(retrieved_at=datetime(2026, 7, 16, tzinfo=UTC))
    )

    assert second.manifest.dataset_id == first.manifest.dataset_id
    assert (tmp_path / first.manifest.dataset_id).is_dir()
    assert len([path for path in tmp_path.iterdir() if path.is_dir()]) == 1


def test_invalid_refresh_does_not_replace_latest(tmp_path: Path) -> None:
    store = DatasetStore(tmp_path)
    first = store.promote(_candidate())
    btc_with_gap = (_bars("BTC/USDT")[0], _bars("BTC/USDT")[2])

    with pytest.raises(ValidationError) as caught:
        store.promote(_candidate(btc=btc_with_gap))

    assert caught.value.code is DataFailureCode.MISSING_BAR
    assert store.resolve("latest").manifest.dataset_id == first.manifest.dataset_id


def test_only_frozen_synchronous_maintenance_hours_may_be_excluded(
    tmp_path: Path,
) -> None:
    assert len(BINANCE_MAINTENANCE_EXCLUSIONS) == 60
    start = datetime(2019, 3, 12, 1, tzinfo=UTC)
    cutoff = datetime(2019, 3, 12, 9, tzinfo=UTC)
    excluded = tuple(
        instant
        for instant in BINANCE_MAINTENANCE_EXCLUSIONS
        if start <= instant < cutoff
    )
    assert len(excluded) == 6

    def rows(symbol: str) -> tuple[KlineData, ...]:
        base = Decimal("100") if symbol == "BTC/USDT" else Decimal("10")
        return tuple(
            KlineData(
                timestamp=start + timedelta(hours=index),
                symbol=symbol,
                exchange="BINANCE_DATA",
                interval="1h",
                open=base,
                high=base + 1,
                low=base - 1,
                close=base,
                volume=Decimal("100"),
            )
            for index in range(8)
            if start + timedelta(hours=index) not in excluded
        )

    dataset = DatasetStore(tmp_path).promote(
        DatasetCandidate(
            source="BINANCE_DATA",
            retrieved_at=datetime(2026, 7, 15, tzinfo=UTC),
            scored_start=start,
            cutoff=cutoff,
            bars_by_symbol={
                "BTC/USDT": rows("BTC/USDT"),
                "ETH/USDT": rows("ETH/USDT"),
            },
            maintenance_exclusions=excluded,
        )
    )

    assert dataset.manifest.maintenance_exclusions == excluded
    assert all(partition.gap_count == 6 for partition in dataset.manifest.partitions)
    assert DatasetStore(tmp_path).resolve("latest").manifest == dataset.manifest


def test_symbol_specific_gap_cannot_be_declared_as_maintenance(tmp_path: Path) -> None:
    excluded = (BINANCE_MAINTENANCE_EXCLUSIONS[0],)
    start = excluded[0] - timedelta(hours=1)
    full = _bars("ETH/USDT")
    full = tuple(replace(row, timestamp=start + timedelta(hours=index)) for index, row in enumerate(full))
    btc = tuple(row for row in full if row.timestamp not in excluded)
    btc = tuple(replace(row, symbol="BTC/USDT") for row in btc)

    with pytest.raises(ValidationError) as caught:
        DatasetStore(tmp_path).promote(
            DatasetCandidate(
                source="BINANCE_DATA",
                retrieved_at=datetime(2026, 7, 15, tzinfo=UTC),
                scored_start=start,
                cutoff=start + timedelta(hours=3),
                bars_by_symbol={"BTC/USDT": btc, "ETH/USDT": full},
                maintenance_exclusions=excluded,
            )
        )

    assert caught.value.code is DataFailureCode.MISSING_BAR


@pytest.mark.parametrize(
    ("bars", "expected_code"),
    [
        (
            _bars("BTC/USDT") + (_bars("BTC/USDT")[-1],),
            DataFailureCode.DUPLICATE_TIMESTAMP,
        ),
        (
            _bars("BTC/USDT")
            + (replace(_bars("BTC/USDT")[-1], close=Decimal("999")),),
            DataFailureCode.CONFLICTING_DUPLICATE,
        ),
        (
            (replace(_bars("BTC/USDT")[0], low=Decimal("102")),)
            + _bars("BTC/USDT")[1:],
            DataFailureCode.INVALID_OHLCV,
        ),
        (
            (replace(_bars("BTC/USDT")[0], timestamp=START.replace(tzinfo=None)),)
            + _bars("BTC/USDT")[1:],
            DataFailureCode.MALFORMED_ROW,
        ),
    ],
)
def test_invalid_rows_are_rejected_with_stable_codes(
    tmp_path: Path,
    bars: tuple[KlineData, ...],
    expected_code: DataFailureCode,
) -> None:
    with pytest.raises(ValidationError) as caught:
        DatasetStore(tmp_path).promote(_candidate(btc=bars))

    assert caught.value.code is expected_code


def test_resolve_rejects_partition_hash_mismatch(tmp_path: Path) -> None:
    store = DatasetStore(tmp_path)
    dataset = store.promote(_candidate())
    partition = dataset.manifest.partitions[0]
    partition_path = dataset.root / partition.path
    partition_path.write_text(
        partition_path.read_text(encoding="utf-8") + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValidationError) as caught:
        store.resolve(dataset.manifest.dataset_id)

    assert caught.value.code is DataFailureCode.HASH_MISMATCH


def test_manifest_uses_canonical_decimal_strings(tmp_path: Path) -> None:
    dataset = DatasetStore(tmp_path).promote(_candidate())
    partition_path = dataset.root / "BTCUSDT-1h-2025.jsonl"
    actual = partition_path.read_text(encoding="utf-8")
    expected = Path(
        "tests/fixtures/advisor_validation/history/BTCUSDT-1h-2025.jsonl"
    ).read_text(encoding="utf-8")
    first_line = actual.splitlines()[0]

    assert actual == expected
    assert '"open":"100"' in first_line
    assert '"volume":"100.50"' in first_line
    assert '"timestamp":"2025-01-01T00:00:00+00:00"' in first_line

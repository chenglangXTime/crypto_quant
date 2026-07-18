"""Immutable local datasets for public advisor historical validation."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence
from urllib.parse import urlencode
from uuid import uuid4
from zoneinfo import ZoneInfo

from crypto_quant.advisor_validation.contracts import STRATEGY_SYMBOLS
from crypto_quant.advisor_validation.errors import (
    DataFailureCode,
    ValidationError,
)
from crypto_quant.data.models import KlineData
from crypto_quant.data.rest import HttpJsonClient


DATASET_SCHEMA_VERSION = "advisor-validation-dataset-v2"
_ONE_HOUR = timedelta(hours=1)
_SHANGHAI = ZoneInfo("Asia/Shanghai")

# Frozen exchange-wide maintenance intervals verified against Binance public
# REST history and the BTCUSDT/ETHUSDT official monthly archives. End is
# exclusive. No synthetic candle is created for any excluded hour.
_BINANCE_MAINTENANCE_INTERVALS = (
    ("2019-03-12T02:00:00+00:00", "2019-03-12T08:00:00+00:00"),
    ("2019-05-15T03:00:00+00:00", "2019-05-15T13:00:00+00:00"),
    ("2019-08-15T02:00:00+00:00", "2019-08-15T10:00:00+00:00"),
    ("2019-11-13T02:00:00+00:00", "2019-11-13T04:00:00+00:00"),
    ("2019-11-25T02:00:00+00:00", "2019-11-25T04:00:00+00:00"),
    ("2020-02-09T02:00:00+00:00", "2020-02-09T03:00:00+00:00"),
    ("2020-02-19T12:00:00+00:00", "2020-02-19T17:00:00+00:00"),
    ("2020-03-04T10:00:00+00:00", "2020-03-04T11:00:00+00:00"),
    ("2020-04-25T02:00:00+00:00", "2020-04-25T04:00:00+00:00"),
    ("2020-06-28T02:00:00+00:00", "2020-06-28T05:00:00+00:00"),
    ("2020-11-30T06:00:00+00:00", "2020-11-30T07:00:00+00:00"),
    ("2020-12-21T14:00:00+00:00", "2020-12-21T18:00:00+00:00"),
    ("2020-12-25T02:00:00+00:00", "2020-12-25T03:00:00+00:00"),
    ("2021-02-11T04:00:00+00:00", "2021-02-11T05:00:00+00:00"),
    ("2021-03-06T02:00:00+00:00", "2021-03-06T03:00:00+00:00"),
    ("2021-04-20T02:00:00+00:00", "2021-04-20T04:00:00+00:00"),
    ("2021-04-25T05:00:00+00:00", "2021-04-25T08:00:00+00:00"),
    ("2021-08-13T02:00:00+00:00", "2021-08-13T06:00:00+00:00"),
    ("2021-09-29T07:00:00+00:00", "2021-09-29T09:00:00+00:00"),
    ("2023-03-24T13:00:00+00:00", "2023-03-24T14:00:00+00:00"),
)
BINANCE_MAINTENANCE_EXCLUSIONS = tuple(
    start + index * _ONE_HOUR
    for start_text, end_text in _BINANCE_MAINTENANCE_INTERVALS
    for start, end in (
        (datetime.fromisoformat(start_text), datetime.fromisoformat(end_text)),
    )
    for index in range(int((end - start) / _ONE_HOUR))
)


@dataclass(frozen=True, slots=True)
class PartitionManifest:
    """Integrity metadata for one immutable yearly symbol partition."""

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
    maintenance_exclusions: tuple[datetime, ...] = ()


@dataclass(frozen=True, slots=True)
class DatasetManifest:
    """Content identity and provenance for one complete dataset."""

    schema_version: str
    dataset_id: str
    source: str
    retrieved_at: datetime
    scored_start: datetime
    cutoff: datetime
    partitions: tuple[PartitionManifest, ...]
    maintenance_exclusions: tuple[datetime, ...] = ()


@dataclass(frozen=True, slots=True)
class DatasetCandidate:
    """Unpublished complete history awaiting integrity validation."""

    source: str
    retrieved_at: datetime
    scored_start: datetime
    cutoff: datetime
    bars_by_symbol: Mapping[str, Sequence[KlineData]]
    maintenance_exclusions: tuple[datetime, ...] = ()


@dataclass(frozen=True, slots=True)
class HistoricalDataset:
    """A resolved immutable dataset directory and verified manifest."""

    root: Path
    manifest: DatasetManifest

    def load_bars(self, symbol: str) -> tuple[KlineData, ...]:
        """Load verified canonical partitions for one configured symbol."""
        partitions = sorted(
            (
                partition
                for partition in self.manifest.partitions
                if partition.symbol == symbol
            ),
            key=lambda item: item.first_open,
        )
        if not partitions:
            raise ValidationError(
                DataFailureCode.MANIFEST_MISMATCH,
                {"symbol": symbol},
            )
        rows: list[KlineData] = []
        for partition in partitions:
            rows.extend(_read_partition(self.root / partition.path))
        return tuple(rows)


@dataclass(frozen=True, slots=True)
class _PreparedPartition:
    manifest: PartitionManifest
    content: bytes


class HistoricalKlineSource(Protocol):
    """Public paginated 1h history interface used by acquisition."""

    async def fetch_page(
        self,
        *,
        symbol: str,
        start_ms: int,
        end_ms: int,
        limit: int = 1000,
    ) -> tuple[KlineData, ...]: ...


class JsonClient(Protocol):
    """Minimal async JSON client accepted by the public source."""

    async def get_json(
        self,
        url: str,
        headers: dict[str, str] | None = None,
    ) -> object: ...


class BinanceHistoricalKlineSource:
    """Official public Binance spot 1h K-line source with no credentials."""

    BASE_URL = "https://data-api.binance.vision"

    def __init__(self, *, client: JsonClient | None = None) -> None:
        self.client = client or HttpJsonClient()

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
        try:
            payload = await self.client.get_json(
                f"{self.BASE_URL}/api/v3/klines?{query}"
            )
            return _parse_public_klines(payload, symbol=symbol)
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError(
                DataFailureCode.DOWNLOAD_FAILED,
                {"symbol": symbol},
            ) from exc


class HistoricalDatasetFetcher:
    """Bounded public acquisition that promotes only complete validated data."""

    def __init__(
        self,
        source: HistoricalKlineSource,
        store: "DatasetStore",
        *,
        retry_delays: tuple[float, ...] = (0, 1, 2),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if len(retry_delays) != 3:
            raise ValueError("historical acquisition requires exactly three attempts")
        self.source = source
        self.store = store
        self.retry_delays = retry_delays
        self.sleep = sleep

    async def fetch(
        self,
        *,
        start: date,
        end: date | str,
        now: datetime | None = None,
    ) -> HistoricalDataset:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
        scored_start = _shanghai_midnight(start)
        cutoff = (
            _shanghai_midnight(current.astimezone(_SHANGHAI).date())
            if end == "latest"
            else _shanghai_midnight(end)
            if isinstance(end, date)
            else None
        )
        if cutoff is None or scored_start >= cutoff:
            raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)

        bars_by_symbol: dict[str, tuple[KlineData, ...]] = {}
        for symbol in STRATEGY_SYMBOLS:
            bars_by_symbol[symbol] = await self._fetch_symbol(
                symbol=symbol,
                scored_start=scored_start,
                cutoff=cutoff,
            )
        missing_by_symbol = {
            symbol: _missing_hours(rows, scored_start, cutoff)
            for symbol, rows in bars_by_symbol.items()
        }
        unique_missing = {
            frozenset(missing) for missing in missing_by_symbol.values()
        }
        if len(unique_missing) != 1:
            raise ValidationError(DataFailureCode.MISSING_BAR)
        maintenance_exclusions = tuple(
            sorted(next(iter(unique_missing), frozenset()))
        )
        if not set(maintenance_exclusions).issubset(
            BINANCE_MAINTENANCE_EXCLUSIONS
        ):
            raise ValidationError(DataFailureCode.MISSING_BAR)
        return self.store.promote(
            DatasetCandidate(
                source="BINANCE_DATA",
                retrieved_at=current.astimezone(timezone.utc),
                scored_start=scored_start,
                cutoff=cutoff,
                bars_by_symbol=bars_by_symbol,
                maintenance_exclusions=maintenance_exclusions,
            )
        )

    async def _fetch_symbol(
        self,
        *,
        symbol: str,
        scored_start: datetime,
        cutoff: datetime,
    ) -> tuple[KlineData, ...]:
        cursor = scored_start
        end_ms = int((cutoff - timedelta(milliseconds=1)).timestamp() * 1000)
        collected: dict[datetime, KlineData] = {}
        page_number = 0
        while cursor < cutoff:
            page_number += 1
            page = await self._fetch_with_retries(
                symbol=symbol,
                start_ms=int(cursor.timestamp() * 1000),
                end_ms=end_ms,
                page_number=page_number,
            )
            eligible = tuple(
                row
                for row in page
                if row.timestamp >= scored_start
                and row.timestamp + _ONE_HOUR <= cutoff
            )
            if not eligible:
                break
            for row in eligible:
                existing = collected.get(row.timestamp)
                if existing is not None and existing != row:
                    raise ValidationError(
                        DataFailureCode.CONFLICTING_DUPLICATE,
                        {"symbol": symbol},
                    )
                collected[row.timestamp] = row
            next_cursor = max(row.timestamp for row in eligible) + _ONE_HOUR
            if next_cursor <= cursor:
                raise ValidationError(
                    DataFailureCode.DOWNLOAD_FAILED,
                    {"symbol": symbol, "page": page_number},
                )
            cursor = next_cursor
        return tuple(collected[timestamp] for timestamp in sorted(collected))

    async def _fetch_with_retries(
        self,
        *,
        symbol: str,
        start_ms: int,
        end_ms: int,
        page_number: int,
    ) -> tuple[KlineData, ...]:
        for attempt, delay in enumerate(self.retry_delays, start=1):
            if delay:
                await self.sleep(delay)
            try:
                return await self.source.fetch_page(
                    symbol=symbol,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    limit=1000,
                )
            except Exception as exc:
                if attempt == len(self.retry_delays):
                    raise ValidationError(
                        DataFailureCode.DOWNLOAD_FAILED,
                        {"symbol": symbol, "page": page_number},
                    ) from exc
        raise AssertionError("unreachable retry state")


class DatasetStore:
    """Validate, publish, and resolve immutable local research datasets."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def resolve(self, reference: str) -> HistoricalDataset:
        """Resolve an immutable dataset ID or the atomically pinned latest ID."""
        dataset_id = self._resolve_id(reference)
        return self._read_dataset(self.root / dataset_id, expected_id=dataset_id)

    def promote(self, candidate: DatasetCandidate) -> HistoricalDataset:
        """Validate all content before atomically publishing and pinning it."""
        prepared = _prepare_candidate(candidate)
        dataset_id = _dataset_id(
            source=candidate.source,
            scored_start=candidate.scored_start,
            cutoff=candidate.cutoff,
            partitions=tuple(item.manifest for item in prepared),
        )
        manifest = DatasetManifest(
            schema_version=DATASET_SCHEMA_VERSION,
            dataset_id=dataset_id,
            source=candidate.source,
            retrieved_at=candidate.retrieved_at,
            scored_start=candidate.scored_start,
            cutoff=candidate.cutoff,
            partitions=tuple(item.manifest for item in prepared),
            maintenance_exclusions=tuple(candidate.maintenance_exclusions),
        )

        self.root.mkdir(parents=True, exist_ok=True)
        final_path = self.root / dataset_id
        if final_path.exists():
            resolved = self._read_dataset(final_path, expected_id=dataset_id)
            self._write_latest(dataset_id)
            return resolved

        staging = self.root / f".staging-{uuid4().hex}"
        staging.mkdir()
        try:
            for item in prepared:
                _write_fsynced(staging / item.manifest.path, item.content)
            _write_fsynced(
                staging / "manifest.json",
                _canonical_json(_manifest_to_dict(manifest)) + b"\n",
            )
            _fsync_directory(staging)
            self._read_dataset(staging, expected_id=dataset_id)
            os.replace(staging, final_path)
            _fsync_directory(self.root)
            self._write_latest(dataset_id)
        except BaseException:
            if staging.exists():
                shutil.rmtree(staging)
            raise
        return self._read_dataset(final_path, expected_id=dataset_id)

    def _resolve_id(self, reference: str) -> str:
        if reference != "latest":
            return _validated_dataset_id(reference)
        index_path = self.root / "latest.json"
        try:
            payload = json.loads(index_path.read_text(encoding="utf-8"))
            dataset_id = payload["dataset_id"]
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValidationError(DataFailureCode.MANIFEST_MISMATCH) from exc
        if not isinstance(dataset_id, str):
            raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
        return _validated_dataset_id(dataset_id)

    def _write_latest(self, dataset_id: str) -> None:
        temporary = self.root / f".latest-{uuid4().hex}.tmp"
        try:
            _write_fsynced(
                temporary,
                _canonical_json({"dataset_id": dataset_id}) + b"\n",
            )
            os.replace(temporary, self.root / "latest.json")
            _fsync_directory(self.root)
        finally:
            if temporary.exists():
                temporary.unlink()

    def _read_dataset(self, path: Path, *, expected_id: str) -> HistoricalDataset:
        try:
            raw_manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
            manifest = _manifest_from_dict(raw_manifest)
        except ValidationError:
            raise
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise ValidationError(DataFailureCode.MANIFEST_MISMATCH) from exc

        if manifest.schema_version != DATASET_SCHEMA_VERSION:
            raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
        if manifest.dataset_id != expected_id:
            raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
        calculated_id = _dataset_id(
            source=manifest.source,
            scored_start=manifest.scored_start,
            cutoff=manifest.cutoff,
            partitions=manifest.partitions,
        )
        if calculated_id != manifest.dataset_id:
            raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)

        bars_by_symbol: dict[str, list[KlineData]] = {
            symbol: [] for symbol in STRATEGY_SYMBOLS
        }
        for partition in manifest.partitions:
            if Path(partition.path).name != partition.path:
                raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
            partition_path = path / partition.path
            try:
                content = partition_path.read_bytes()
            except OSError as exc:
                raise ValidationError(DataFailureCode.MANIFEST_MISMATCH) from exc
            if hashlib.sha256(content).hexdigest() != partition.sha256:
                raise ValidationError(
                    DataFailureCode.HASH_MISMATCH,
                    {"partition": partition.path},
                )
            partition_rows = _read_partition(partition_path)
            _validate_partition_rows(partition_rows, partition)
            if partition.symbol not in bars_by_symbol:
                raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
            bars_by_symbol[partition.symbol].extend(partition_rows)

        if set(bars_by_symbol) != set(STRATEGY_SYMBOLS):
            raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
        for symbol, symbol_rows in bars_by_symbol.items():
            _validate_symbol_rows(
                symbol,
                tuple(symbol_rows),
                source=manifest.source,
                scored_start=manifest.scored_start,
                cutoff=manifest.cutoff,
                maintenance_exclusions=manifest.maintenance_exclusions,
            )
            partition_exclusions = {
                instant
                for partition in manifest.partitions
                if partition.symbol == symbol
                for instant in partition.maintenance_exclusions
            }
            if partition_exclusions != set(manifest.maintenance_exclusions):
                raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
        return HistoricalDataset(path, manifest)


def _prepare_candidate(candidate: DatasetCandidate) -> tuple[_PreparedPartition, ...]:
    _require_utc(candidate.retrieved_at)
    _require_utc(candidate.scored_start)
    _require_utc(candidate.cutoff)
    if not candidate.source or candidate.scored_start >= candidate.cutoff:
        raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
    if set(candidate.bars_by_symbol) != set(STRATEGY_SYMBOLS):
        raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
    exclusions = _validated_maintenance_exclusions(
        candidate.source,
        candidate.maintenance_exclusions,
        candidate.scored_start,
        candidate.cutoff,
    )

    prepared: list[_PreparedPartition] = []
    for symbol in STRATEGY_SYMBOLS:
        rows = tuple(candidate.bars_by_symbol[symbol])
        _validate_symbol_rows(
            symbol,
            rows,
            source=candidate.source,
            scored_start=candidate.scored_start,
            cutoff=candidate.cutoff,
            maintenance_exclusions=exclusions,
        )
        by_year: dict[int, list[KlineData]] = {}
        for row in rows:
            by_year.setdefault(row.timestamp.year, []).append(row)
        for year, yearly_rows in sorted(by_year.items()):
            yearly_exclusions = tuple(
                instant for instant in exclusions if instant.year == year
            )
            content = b"".join(_canonical_row(row) + b"\n" for row in yearly_rows)
            path = f"{symbol.replace('/', '')}-1h-{year}.jsonl"
            manifest = PartitionManifest(
                path=path,
                symbol=symbol,
                interval="1h",
                first_open=yearly_rows[0].timestamp,
                last_open=yearly_rows[-1].timestamp,
                row_count=len(yearly_rows),
                sha256=hashlib.sha256(content).hexdigest(),
                gap_count=len(yearly_exclusions),
                duplicate_count=0,
                conflict_count=0,
                invalid_row_count=0,
                maintenance_exclusions=yearly_exclusions,
            )
            prepared.append(_PreparedPartition(manifest, content))
    return tuple(sorted(prepared, key=lambda item: item.manifest.path))


def _parse_public_klines(payload: object, *, symbol: str) -> tuple[KlineData, ...]:
    if not isinstance(payload, list):
        raise ValidationError(
            DataFailureCode.DOWNLOAD_FAILED,
            {"symbol": symbol},
        )
    rows: list[KlineData] = []
    try:
        for raw in payload:
            if not isinstance(raw, list) or len(raw) < 6:
                raise ValueError("malformed public kline")
            timestamp_ms = int(raw[0])
            rows.append(
                KlineData(
                    timestamp=datetime.fromtimestamp(
                        timestamp_ms / 1000,
                        tz=timezone.utc,
                    ),
                    symbol=symbol,
                    exchange="BINANCE_DATA",
                    interval="1h",
                    open=Decimal(str(raw[1])),
                    high=Decimal(str(raw[2])),
                    low=Decimal(str(raw[3])),
                    close=Decimal(str(raw[4])),
                    volume=Decimal(str(raw[5])),
                )
            )
    except (IndexError, TypeError, ValueError, ArithmeticError) as exc:
        raise ValidationError(
            DataFailureCode.DOWNLOAD_FAILED,
            {"symbol": symbol},
        ) from exc
    return tuple(rows)


def _shanghai_midnight(value: date) -> datetime:
    return datetime.combine(value, time.min, tzinfo=_SHANGHAI).astimezone(
        timezone.utc
    )


def _validate_symbol_rows(
    symbol: str,
    rows: Sequence[KlineData],
    *,
    source: str,
    scored_start: datetime,
    cutoff: datetime,
    maintenance_exclusions: Sequence[datetime] = (),
) -> None:
    if not rows:
        raise ValidationError(DataFailureCode.MISSING_BAR, {"symbol": symbol})
    seen: dict[datetime, KlineData] = {}
    for row in rows:
        existing = seen.get(row.timestamp)
        if existing is not None:
            code = (
                DataFailureCode.DUPLICATE_TIMESTAMP
                if existing == row
                else DataFailureCode.CONFLICTING_DUPLICATE
            )
            raise ValidationError(code, {"symbol": symbol})
        _validate_row(row, symbol=symbol, source=source)
        seen[row.timestamp] = row
    if _missing_hours(rows, scored_start, cutoff) != set(
        maintenance_exclusions
    ):
        raise ValidationError(DataFailureCode.MISSING_BAR, {"symbol": symbol})


def _validate_row(row: KlineData, *, symbol: str, source: str) -> None:
    try:
        _require_utc(row.timestamp)
    except ValidationError as exc:
        raise ValidationError(DataFailureCode.MALFORMED_ROW, {"symbol": symbol}) from exc
    if row.symbol != symbol or row.interval != "1h" or row.exchange != source:
        raise ValidationError(DataFailureCode.MALFORMED_ROW, {"symbol": symbol})
    prices = (row.open, row.high, row.low, row.close)
    if (
        any(not price.is_finite() or price <= 0 for price in prices)
        or not row.volume.is_finite()
        or row.volume < 0
        or not row.bid_ask_spread.is_finite()
        or row.bid_ask_spread < 0
        or not (row.low <= row.open <= row.high)
        or not (row.low <= row.close <= row.high)
    ):
        raise ValidationError(DataFailureCode.INVALID_OHLCV, {"symbol": symbol})


def _validate_partition_rows(
    rows: Sequence[KlineData],
    manifest: PartitionManifest,
) -> None:
    observed_exclusions = _missing_hours(
        rows,
        rows[0].timestamp if rows else manifest.first_open,
        (rows[-1].timestamp + _ONE_HOUR) if rows else manifest.last_open,
    )
    if (
        len(rows) != manifest.row_count
        or not rows
        or rows[0].timestamp != manifest.first_open
        or rows[-1].timestamp != manifest.last_open
        or any(row.symbol != manifest.symbol for row in rows)
        or any(row.interval != manifest.interval for row in rows)
        or any(row.timestamp.year != rows[0].timestamp.year for row in rows)
        or manifest.gap_count != len(manifest.maintenance_exclusions)
        or observed_exclusions != set(manifest.maintenance_exclusions)
    ):
        raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)


def _canonical_row(row: KlineData) -> bytes:
    return _canonical_json(
        {
            "bid_ask_spread": str(row.bid_ask_spread),
            "close": str(row.close),
            "exchange": row.exchange,
            "high": str(row.high),
            "interval": row.interval,
            "low": str(row.low),
            "open": str(row.open),
            "symbol": row.symbol,
            "timestamp": row.timestamp.isoformat(),
            "volume": str(row.volume),
        }
    )


def _read_partition(path: Path) -> tuple[KlineData, ...]:
    rows: list[KlineData] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        for line in lines:
            if not line:
                raise ValueError("empty row")
            payload = json.loads(line)
            row = KlineData.from_mapping(payload)
            if _canonical_row(row).decode("utf-8") != line:
                raise ValueError("non-canonical row")
            rows.append(row)
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise ValidationError(DataFailureCode.MALFORMED_ROW) from exc
    return tuple(rows)


def _dataset_id(
    *,
    source: str,
    scored_start: datetime,
    cutoff: datetime,
    partitions: Sequence[PartitionManifest],
) -> str:
    identity = {
        "schema_version": DATASET_SCHEMA_VERSION,
        "source": source,
        "scored_start": scored_start.isoformat(),
        "cutoff": cutoff.isoformat(),
        "partitions": [
            {
                "path": item.path,
                "sha256": item.sha256,
                "maintenance_exclusions": [
                    instant.isoformat()
                    for instant in item.maintenance_exclusions
                ],
            }
            for item in sorted(partitions, key=lambda item: item.path)
        ],
    }
    return hashlib.sha256(_canonical_json(identity)).hexdigest()


def _manifest_to_dict(manifest: DatasetManifest) -> dict[str, Any]:
    return {
        "schema_version": manifest.schema_version,
        "dataset_id": manifest.dataset_id,
        "source": manifest.source,
        "retrieved_at": manifest.retrieved_at.isoformat(),
        "scored_start": manifest.scored_start.isoformat(),
        "cutoff": manifest.cutoff.isoformat(),
        "maintenance_exclusions": [
            instant.isoformat() for instant in manifest.maintenance_exclusions
        ],
        "partitions": [
            {
                "path": item.path,
                "symbol": item.symbol,
                "interval": item.interval,
                "first_open": item.first_open.isoformat(),
                "last_open": item.last_open.isoformat(),
                "row_count": item.row_count,
                "sha256": item.sha256,
                "gap_count": item.gap_count,
                "duplicate_count": item.duplicate_count,
                "conflict_count": item.conflict_count,
                "invalid_row_count": item.invalid_row_count,
                "maintenance_exclusions": [
                    instant.isoformat()
                    for instant in item.maintenance_exclusions
                ],
            }
            for item in manifest.partitions
        ],
    }


def _manifest_from_dict(payload: object) -> DatasetManifest:
    if not isinstance(payload, dict):
        raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
    partitions_payload = payload["partitions"]
    if not isinstance(partitions_payload, list):
        raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
    partitions = tuple(
        PartitionManifest(
            path=str(item["path"]),
            symbol=str(item["symbol"]),
            interval=str(item["interval"]),
            first_open=_parse_utc(str(item["first_open"])),
            last_open=_parse_utc(str(item["last_open"])),
            row_count=int(item["row_count"]),
            sha256=str(item["sha256"]),
            gap_count=int(item["gap_count"]),
            duplicate_count=int(item["duplicate_count"]),
            conflict_count=int(item["conflict_count"]),
            invalid_row_count=int(item["invalid_row_count"]),
            maintenance_exclusions=tuple(
                _parse_utc(str(value))
                for value in item.get("maintenance_exclusions", [])
            ),
        )
        for item in partitions_payload
    )
    return DatasetManifest(
        schema_version=str(payload["schema_version"]),
        dataset_id=_validated_dataset_id(str(payload["dataset_id"])),
        source=str(payload["source"]),
        retrieved_at=_parse_utc(str(payload["retrieved_at"])),
        scored_start=_parse_utc(str(payload["scored_start"])),
        cutoff=_parse_utc(str(payload["cutoff"])),
        partitions=partitions,
        maintenance_exclusions=tuple(
            _parse_utc(str(value))
            for value in payload.get("maintenance_exclusions", [])
        ),
    )


def _missing_hours(
    rows: Sequence[KlineData],
    start: datetime,
    cutoff: datetime,
) -> set[datetime]:
    actual = {row.timestamp for row in rows}
    count = int((cutoff - start) / _ONE_HOUR)
    expected = {start + index * _ONE_HOUR for index in range(count)}
    if actual - expected:
        raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
    return expected - actual


def _validated_maintenance_exclusions(
    source: str,
    exclusions: Sequence[datetime],
    start: datetime,
    cutoff: datetime,
) -> tuple[datetime, ...]:
    normalized = tuple(sorted(exclusions))
    if len(normalized) != len(set(normalized)):
        raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
    for instant in normalized:
        _require_utc(instant)
    if any(not start <= instant < cutoff for instant in normalized):
        raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
    if normalized and (
        source != "BINANCE_DATA"
        or not set(normalized).issubset(BINANCE_MAINTENANCE_EXCLUSIONS)
    ):
        raise ValidationError(DataFailureCode.MISSING_BAR)
    return normalized


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    _require_utc(parsed)
    return parsed


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)


def _validated_dataset_id(value: str) -> str:
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise ValidationError(DataFailureCode.MANIFEST_MISMATCH)
    return value


def _canonical_json(payload: object) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _write_fsynced(path: Path, content: bytes) -> None:
    with path.open("xb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

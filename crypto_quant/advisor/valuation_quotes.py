"""Deterministic public price marks for full-portfolio valuation."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any, Protocol

from crypto_quant.data.rest import MarketSnapshot


class QuoteQuality(str, Enum):
    """Normalized quality classification for a valuation quote."""

    CROSS_CHECKED = "cross_checked"
    SINGLE_SOURCE = "single_source"
    MISSING = "missing"
    STALE = "stale"
    INVALID = "invalid"
    CONFLICTED = "conflicted"


@dataclass(frozen=True, slots=True)
class ValuationQuote:
    """One normalized public market mark with safe provenance metadata."""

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
    """All position marks captured for one advisor cycle."""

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


Candidate = tuple[Decimal, str, datetime]


class PublicValuationQuoteService:
    """Fetch and classify public exchange and reference-price marks."""

    def __init__(
        self,
        *,
        exchange: ExchangeQuoteSource,
        coingecko: ReferencePriceSource,
        coin_id_by_symbol: dict[str, str],
        max_age: timedelta,
        max_deviation: Decimal,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.exchange = exchange
        self.coingecko = coingecko
        self.coin_id_by_symbol = dict(coin_id_by_symbol)
        self.max_age = max_age
        self.max_deviation = max_deviation
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    async def fetch(
        self,
        symbols: tuple[str, ...],
        *,
        as_of: datetime,
    ) -> ValuationQuoteBatch:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        normalized_as_of = as_of.astimezone(timezone.utc)
        ordered = tuple(sorted(set(symbols)))
        unknown = tuple(symbol for symbol in ordered if symbol not in self.coin_id_by_symbol)
        if unknown:
            raise ValueError("symbols must have configured CoinGecko identities")
        if not ordered:
            return ValuationQuoteBatch(as_of=normalized_as_of, quotes={})

        exchange_rows = await asyncio.gather(
            *(self.exchange.snapshot(symbol) for symbol in ordered),
            return_exceptions=True,
        )
        coin_ids = sorted({self.coin_id_by_symbol[symbol] for symbol in ordered})
        try:
            references = await self.coingecko.simple_price(coin_ids, "usd")
        except Exception:
            references = {}
        retrieved_at = self.clock()
        if retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
            raise ValueError("retrieval time must be timezone-aware")
        normalized_retrieved_at = retrieved_at.astimezone(timezone.utc)
        if normalized_retrieved_at < normalized_as_of:
            raise ValueError("retrieval time must not precede as_of")
        quotes = {
            symbol: self._classify(
                symbol=symbol,
                exchange_result=exchange_result,
                reference_row=references.get(self.coin_id_by_symbol[symbol]),
                retrieved_at=normalized_retrieved_at,
            )
            for symbol, exchange_result in zip(ordered, exchange_rows, strict=True)
        }
        return ValuationQuoteBatch(as_of=normalized_as_of, quotes=quotes)

    def _candidate(
        self,
        *,
        value: object,
        source: str,
        timestamp: datetime | None,
        retrieved_at: datetime,
    ) -> tuple[Candidate | None, str | None]:
        try:
            price = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            return None, "invalid_price"
        if not price.is_finite() or price <= 0:
            return None, "invalid_price"
        if timestamp is None or timestamp.tzinfo is None or timestamp.utcoffset() is None:
            return None, "invalid_timestamp"
        normalized = timestamp.astimezone(timezone.utc)
        if normalized > retrieved_at:
            return None, "future_timestamp"
        if retrieved_at - normalized > self.max_age:
            return None, "stale_quote"
        return (price, source, normalized), None

    def _classify(
        self,
        *,
        symbol: str,
        exchange_result: MarketSnapshot | BaseException,
        reference_row: dict[str, Any] | None,
        retrieved_at: datetime,
    ) -> ValuationQuote:
        issues: list[str] = []
        exchange_candidate: Candidate | None = None
        if isinstance(exchange_result, BaseException):
            issues.append("exchange_unavailable")
        else:
            exchange_candidate, issue = self._candidate(
                value=exchange_result.last_price,
                source=exchange_result.exchange,
                timestamp=exchange_result.timestamp,
                retrieved_at=retrieved_at,
            )
            if issue:
                issues.append(issue)

        reference_candidate: Candidate | None = None
        if not reference_row:
            issues.append("reference_unavailable")
        else:
            updated = reference_row.get("last_updated_at")
            try:
                reference_time = (
                    datetime.fromtimestamp(int(updated), tz=timezone.utc)
                    if updated is not None
                    else None
                )
            except (OverflowError, OSError, TypeError, ValueError):
                reference_time = None
            reference_candidate, issue = self._candidate(
                value=reference_row.get("usd"),
                source="COINGECKO",
                timestamp=reference_time,
                retrieved_at=retrieved_at,
            )
            if issue:
                issues.append(issue)

        candidates = [
            item
            for item in (exchange_candidate, reference_candidate)
            if item is not None
        ]
        issue_codes = tuple(sorted(set(issues)))
        if len(candidates) == 2:
            primary, reference = candidates
            sources = (primary[1], reference[1])
            source_timestamp = max(primary[2], reference[2])
            if abs(primary[0] - reference[0]) / reference[0] > self.max_deviation:
                return ValuationQuote(
                    symbol=symbol,
                    price=None,
                    quality=QuoteQuality.CONFLICTED,
                    sources=sources,
                    source_timestamp=source_timestamp,
                    retrieved_at=retrieved_at,
                    issue_codes=tuple(
                        sorted({*issue_codes, "cross_source_conflict"})
                    ),
                )
            return ValuationQuote(
                symbol=symbol,
                price=primary[0],
                quality=QuoteQuality.CROSS_CHECKED,
                sources=sources,
                source_timestamp=source_timestamp,
                retrieved_at=retrieved_at,
                issue_codes=issue_codes,
            )
        if len(candidates) == 1:
            price, source, timestamp = candidates[0]
            return ValuationQuote(
                symbol=symbol,
                price=price,
                quality=QuoteQuality.SINGLE_SOURCE,
                sources=(source,),
                source_timestamp=timestamp,
                retrieved_at=retrieved_at,
                issue_codes=issue_codes,
            )

        if any(
            code in issue_codes
            for code in ("invalid_price", "invalid_timestamp", "future_timestamp")
        ):
            quality = QuoteQuality.INVALID
        elif "stale_quote" in issue_codes:
            quality = QuoteQuality.STALE
        else:
            quality = QuoteQuality.MISSING
        return ValuationQuote(
            symbol=symbol,
            price=None,
            quality=quality,
            sources=(),
            source_timestamp=None,
            retrieved_at=retrieved_at,
            issue_codes=issue_codes,
        )

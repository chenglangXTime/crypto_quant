"""REST market data clients for live operation."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from crypto_quant.data.models import KlineData


@dataclass(frozen=True, slots=True)
class MarketSnapshot:
    """Point-in-time market snapshot from an external venue."""

    timestamp: datetime
    symbol: str
    exchange: str
    last_price: Decimal
    bid_price: Decimal
    ask_price: Decimal
    volume_24h: Decimal
    quote_volume_24h: Decimal
    price_change_pct_24h: Decimal
    source: str

    @property
    def spread(self) -> Decimal:
        """Current bid/ask spread."""
        return self.ask_price - self.bid_price


class HttpJsonClient:
    """Small async JSON HTTP client using the Python standard library."""

    def __init__(self, *, timeout: float = 4.0) -> None:
        self.timeout = timeout

    async def get_json(self, url: str, headers: dict[str, str] | None = None) -> Any:
        """GET a URL and decode JSON.

        Args:
            url: Full URL.
            headers: Optional request headers.

        Returns:
            Decoded JSON payload.
        """
        return await asyncio.to_thread(self._request_json, "GET", url, None, headers or {})

    async def request_json(
        self,
        method: str,
        url: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Send an HTTP request and decode JSON.

        Args:
            method: HTTP method.
            url: Full URL.
            body: Optional request body.
            headers: Optional request headers.

        Returns:
            Decoded JSON payload.
        """
        return await asyncio.to_thread(self._request_json, method, url, body, headers or {})

    def _request_json(self, method: str, url: str, body: bytes | None, headers: dict[str, str]) -> Any:
        request = Request(url, data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = response.read().decode("utf-8")
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code} for {url}: {detail}") from exc
        return json.loads(payload) if payload else {}


class BinanceSpotMarketData:
    """Binance Spot public REST market data client."""

    def __init__(
        self,
        *,
        base_url: str = "https://api.binance.com",
        exchange: str = "BINANCE",
        http: HttpJsonClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.exchange = exchange
        self.http = http or HttpJsonClient()

    async def snapshot(self, symbol: str) -> MarketSnapshot:
        """Fetch latest 24h ticker and order-book top of book.

        Args:
            symbol: Internal symbol such as `BTC/USDT`.

        Returns:
            Normalized market snapshot.
        """
        venue_symbol = to_binance_symbol(symbol)
        ticker = await self._get("/api/v3/ticker/24hr", {"symbol": venue_symbol})
        book = await self._get("/api/v3/ticker/bookTicker", {"symbol": venue_symbol})
        timestamp = datetime.fromtimestamp(int(ticker.get("closeTime", 0)) / 1000, tz=timezone.utc)
        return MarketSnapshot(
            timestamp=timestamp,
            symbol=symbol,
            exchange=self.exchange,
            last_price=Decimal(str(ticker["lastPrice"])),
            bid_price=Decimal(str(book["bidPrice"])),
            ask_price=Decimal(str(book["askPrice"])),
            volume_24h=Decimal(str(ticker.get("volume", "0"))),
            quote_volume_24h=Decimal(str(ticker.get("quoteVolume", "0"))),
            price_change_pct_24h=Decimal(str(ticker.get("priceChangePercent", "0"))),
            source=f"{self.base_url}/api/v3",
        )

    async def klines(self, symbol: str, interval: str, limit: int = 100) -> list[KlineData]:
        """Fetch latest OHLCV candles.

        Args:
            symbol: Internal symbol such as `BTC/USDT`.
            interval: Binance interval such as `1h`.
            limit: Number of candles to request.

        Returns:
            Chronologically sorted normalized bars.
        """
        params = {"symbol": to_binance_symbol(symbol), "interval": interval, "limit": str(limit)}
        rows = await self._get("/api/v3/klines", params)
        bars = [self._parse_kline(row, symbol, interval) for row in rows]
        return sorted(bars, key=lambda item: item.timestamp)

    async def exchange_info(self, symbol: str) -> dict[str, Any]:
        """Fetch exchange trading rules for a symbol.

        Args:
            symbol: Internal symbol such as `BTC/USDT`.

        Returns:
            Raw symbol payload from Binance exchangeInfo.
        """
        payload = await self._get("/api/v3/exchangeInfo", {"symbol": to_binance_symbol(symbol)})
        symbols = payload.get("symbols", [])
        if not symbols:
            raise RuntimeError(f"No exchangeInfo symbol returned for {symbol}.")
        return dict(symbols[0])

    async def _get(self, path: str, params: dict[str, str]) -> Any:
        query = urlencode(params)
        return await self.http.get_json(f"{self.base_url}{path}?{query}")

    def _parse_kline(self, row: list[Any], symbol: str, interval: str) -> KlineData:
        return KlineData(
            timestamp=datetime.fromtimestamp(int(row[0]) / 1000, tz=timezone.utc),
            symbol=symbol,
            exchange=self.exchange,
            interval=interval,
            open=Decimal(str(row[1])),
            high=Decimal(str(row[2])),
            low=Decimal(str(row[3])),
            close=Decimal(str(row[4])),
            volume=Decimal(str(row[5])),
        )


class CoinGeckoMarketData:
    """CoinGecko price client used as an independent price cross-check."""

    def __init__(
        self,
        *,
        base_url: str = "https://api.coingecko.com/api/v3",
        api_key: str | None = None,
        http: HttpJsonClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.http = http or HttpJsonClient()

    async def simple_price(self, ids: list[str], vs_currency: str = "usd") -> dict[str, dict[str, Any]]:
        """Fetch simple latest price payloads.

        Args:
            ids: CoinGecko asset IDs such as `bitcoin`.
            vs_currency: Quote currency.

        Returns:
            Raw CoinGecko simple price mapping.
        """
        params = {
            "ids": ",".join(ids),
            "vs_currencies": vs_currency,
            "include_market_cap": "true",
            "include_24hr_vol": "true",
            "include_24hr_change": "true",
            "include_last_updated_at": "true",
        }
        headers = {"x-cg-demo-api-key": self.api_key} if self.api_key else {}
        return await self.http.get_json(f"{self.base_url}/simple/price?{urlencode(params)}", headers)

    async def ohlc(self, coin_id: str, symbol: str, interval: str, limit: int) -> list[KlineData]:
        """Fetch OHLC candles for a CoinGecko asset ID.

        Args:
            coin_id: CoinGecko asset ID.
            symbol: Internal trading symbol.
            interval: Requested interval label kept in normalized bars.
            limit: Number of latest bars to return.

        Returns:
            Normalized OHLC bars with zero volume.
        """
        params = {"vs_currency": "usd", "days": str(self._days_for_limit(limit))}
        rows = await self.http.get_json(f"{self.base_url}/coins/{coin_id}/ohlc?{urlencode(params)}")
        bars = [
            KlineData(
                timestamp=datetime.fromtimestamp(int(row[0]) / 1000, tz=timezone.utc),
                symbol=symbol,
                exchange="COINGECKO",
                interval=interval,
                open=Decimal(str(row[1])),
                high=Decimal(str(row[2])),
                low=Decimal(str(row[3])),
                close=Decimal(str(row[4])),
                volume=Decimal("0"),
            )
            for row in rows
        ]
        return sorted(bars, key=lambda item: item.timestamp)[-limit:]

    def _days_for_limit(self, limit: int) -> int:
        if limit <= 24:
            return 1
        if limit <= 168:
            return 7
        if limit <= 720:
            return 30
        return 90


class CompositeMarketDataService:
    """Market data service combining exchange-native data and optional cross-checks."""

    def __init__(
        self,
        primary: BinanceSpotMarketData,
        *,
        fallbacks: list[BinanceSpotMarketData] | None = None,
        coingecko: CoinGeckoMarketData | None = None,
    ) -> None:
        self.primary = primary
        self.fallbacks = fallbacks or []
        self.coingecko = coingecko

    async def snapshot(self, symbol: str) -> MarketSnapshot:
        """Fetch the latest exchange-native snapshot.

        Args:
            symbol: Internal symbol.

        Returns:
            Market snapshot.
        """
        errors: list[str] = []
        for source in [self.primary, *self.fallbacks]:
            try:
                return await source.snapshot(symbol)
            except Exception as exc:
                errors.append(f"{source.base_url}: {exc}")
        gecko_snapshot = await self._coingecko_snapshot(symbol)
        if gecko_snapshot is not None:
            return gecko_snapshot
        raise RuntimeError("No market data source available: " + " | ".join(errors))

    async def klines(self, symbol: str, interval: str, limit: int = 100) -> list[KlineData]:
        """Fetch latest exchange-native candles.

        Args:
            symbol: Internal symbol.
            interval: Candle interval.
            limit: Number of bars.

        Returns:
            Normalized bars.
        """
        errors: list[str] = []
        for source in [self.primary, *self.fallbacks]:
            try:
                return await source.klines(symbol, interval, limit)
            except Exception as exc:
                errors.append(f"{source.base_url}: {exc}")
        gecko_bars = await self._coingecko_klines(symbol, interval, limit)
        if gecko_bars:
            return gecko_bars
        raise RuntimeError("No kline source available: " + " | ".join(errors))

    async def cross_check_usd(self, coin_id: str) -> dict[str, dict[str, Any]] | None:
        """Fetch CoinGecko USD price cross-check when configured.

        Args:
            coin_id: CoinGecko asset ID.

        Returns:
            CoinGecko simple price payload or `None`.
        """
        if self.coingecko is None:
            return None
        return await self.coingecko.simple_price([coin_id], "usd")

    async def _coingecko_snapshot(self, symbol: str) -> MarketSnapshot | None:
        if self.coingecko is None:
            return None
        coin_id = coin_id_from_symbol(symbol)
        if coin_id is None:
            return None
        payload = await self.coingecko.simple_price([coin_id], "usd")
        row = payload.get(coin_id)
        if not row:
            return None
        price = Decimal(str(row["usd"]))
        updated = int(row.get("last_updated_at", 0))
        timestamp = datetime.fromtimestamp(updated, tz=timezone.utc) if updated else datetime.now(timezone.utc)
        return MarketSnapshot(
            timestamp=timestamp,
            symbol=symbol,
            exchange="COINGECKO",
            last_price=price,
            bid_price=price,
            ask_price=price,
            volume_24h=Decimal("0"),
            quote_volume_24h=Decimal(str(row.get("usd_24h_vol", "0"))),
            price_change_pct_24h=Decimal(str(row.get("usd_24h_change", "0"))),
            source=f"{self.coingecko.base_url}/simple/price",
        )

    async def _coingecko_klines(self, symbol: str, interval: str, limit: int) -> list[KlineData]:
        if self.coingecko is None:
            return []
        coin_id = coin_id_from_symbol(symbol)
        if coin_id is None:
            return []
        return await self.coingecko.ohlc(coin_id, symbol, interval, limit)


def to_binance_symbol(symbol: str) -> str:
    """Convert internal pair notation to Binance symbol notation.

    Args:
        symbol: Symbol such as `BTC/USDT` or `BTCUSDT`.

    Returns:
        Binance symbol such as `BTCUSDT`.
    """
    return symbol.replace("/", "").replace("-", "").upper()


def from_binance_symbol(symbol: str, quote_assets: tuple[str, ...] = ("USDT", "USDC", "BTC", "ETH")) -> str:
    """Convert a Binance symbol into internal slash notation.

    Args:
        symbol: Binance symbol.
        quote_assets: Known quote assets.

    Returns:
        Internal symbol.
    """
    upper = symbol.upper()
    for quote in quote_assets:
        if upper.endswith(quote):
            return f"{upper[: -len(quote)]}/{quote}"
    return upper


def coin_id_from_symbol(symbol: str) -> str | None:
    """Map common trading symbols to CoinGecko IDs.

    Args:
        symbol: Internal symbol such as `BTC/USDT`.

    Returns:
        CoinGecko coin ID when known.
    """
    base = symbol.split("/")[0].upper()
    mapping = {
        "BTC": "bitcoin",
        "ETH": "ethereum",
        "SOL": "solana",
        "BNB": "binancecoin",
        "XRP": "ripple",
        "DOGE": "dogecoin",
        "ADA": "cardano",
        "AVAX": "avalanche-2",
        "LINK": "chainlink",
        "DOT": "polkadot",
    }
    return mapping.get(base)

"""Market data ingestion and quality modules."""

from crypto_quant.data.base import BaseDataGateway
from crypto_quant.data.local import LocalReplayDataGateway
from crypto_quant.data.models import KlineData, TickData
from crypto_quant.data.quality import DataQualityChecker, DataQualityReport
from crypto_quant.data.rest import (
    BinanceSpotMarketData,
    CoinGeckoMarketData,
    CompositeMarketDataService,
    MarketSnapshot,
)

__all__ = [
    "BaseDataGateway",
    "BinanceSpotMarketData",
    "CoinGeckoMarketData",
    "CompositeMarketDataService",
    "DataQualityChecker",
    "DataQualityReport",
    "KlineData",
    "LocalReplayDataGateway",
    "MarketSnapshot",
    "TickData",
]

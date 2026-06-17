"""Common enumerations used across the trading system."""

from __future__ import annotations

from enum import Enum


class Side(str, Enum):
    """Trade direction."""

    BUY = "BUY"
    SELL = "SELL"


class SignalIntent(str, Enum):
    """Signal semantic intent."""

    ENTER = "ENTER"
    EXIT = "EXIT"
    REVERSE = "REVERSE"
    REBALANCE = "REBALANCE"


class MarketType(str, Enum):
    """Supported market types."""

    SPOT = "SPOT"
    PERPETUAL = "PERPETUAL"


class CollateralType(str, Enum):
    """Supported collateral modes for derivatives accounting."""

    USDT = "USDT"
    COIN = "COIN"


"""Strategy signal models."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from crypto_quant.enums import Side, SignalIntent


@dataclass(frozen=True, slots=True)
class SignalData:
    """Normalized signal emitted by strategies."""

    strategy_id: str
    symbol: str
    side: Side
    intent: SignalIntent
    timestamp: datetime
    strength: Decimal = Decimal("1")
    quantity: Decimal | None = None
    target_notional: Decimal | None = None
    reason: str = ""


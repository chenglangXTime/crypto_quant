"""Configurable slippage and fee models."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from crypto_quant.enums import Side


@dataclass(frozen=True, slots=True)
class FeeSchedule:
    """Maker and taker fee schedule in basis points."""

    maker_bps: Decimal = Decimal("1")
    taker_bps: Decimal = Decimal("4")

    def calculate(self, notional: Decimal, *, liquidity: str) -> Decimal:
        """Calculate fee for a notional value.

        Args:
            notional: Absolute trade notional.
            liquidity: `maker` or `taker`.

        Returns:
            Fee in quote currency.
        """
        bps = self.maker_bps if liquidity == "maker" else self.taker_bps
        return notional * bps / Decimal("10000")


@dataclass(frozen=True, slots=True)
class SlippageModel:
    """Simple side-aware basis-point slippage estimator."""

    slippage_bps: Decimal = Decimal("2")

    def estimate_price(self, reference_price: Decimal, side: Side) -> Decimal:
        """Estimate executable price after slippage.

        Args:
            reference_price: Mid or close price.
            side: Order direction.

        Returns:
            Slippage-adjusted execution price.
        """
        adjustment = self.slippage_bps / Decimal("10000")
        if side == Side.BUY:
            return reference_price * (Decimal("1") + adjustment)
        return reference_price * (Decimal("1") - adjustment)


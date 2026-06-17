"""Position sizing models."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from crypto_quant.data.models import KlineData


@dataclass(frozen=True, slots=True)
class KellySizer:
    """Fractional Kelly criterion position sizer."""

    fraction: Decimal = Decimal("0.25")

    def size_fraction(self, win_probability: Decimal, avg_win: Decimal, avg_loss: Decimal) -> Decimal:
        """Calculate a clipped fractional Kelly sizing fraction.

        Args:
            win_probability: Probability of a winning trade.
            avg_win: Average winning trade amount.
            avg_loss: Average losing trade amount, negative or positive.

        Returns:
            Fraction of capital to allocate, clipped to `[0, fraction]`.
        """
        loss = abs(avg_loss)
        if loss == 0 or avg_win <= 0:
            return Decimal("0")
        payoff = avg_win / loss
        edge = win_probability - (Decimal("1") - win_probability) / payoff
        raw = max(Decimal("0"), edge)
        return min(self.fraction, raw * self.fraction)


@dataclass(frozen=True, slots=True)
class VolatilityTargetSizer:
    """ATR-based volatility targeting sizer."""

    target_volatility: Decimal
    atr_period: int = 14

    def target_notional(self, nav: Decimal, bars: list[KlineData]) -> Decimal:
        """Calculate target notional using ATR as a volatility proxy.

        Args:
            nav: Portfolio net asset value.
            bars: Recent OHLCV bars.

        Returns:
            Target notional in quote currency.
        """
        atr = self._atr(bars)
        if atr <= 0 or not bars:
            return Decimal("0")
        price = bars[-1].close
        realized_vol = atr / price
        if realized_vol <= 0:
            return Decimal("0")
        return nav * self.target_volatility / realized_vol

    def _atr(self, bars: list[KlineData]) -> Decimal:
        if len(bars) < 2:
            return Decimal("0")
        sample = bars[-self.atr_period :]
        true_ranges = []
        prev_close = sample[0].close
        for bar in sample[1:]:
            true_ranges.append(max(bar.high - bar.low, abs(bar.high - prev_close), abs(bar.low - prev_close)))
            prev_close = bar.close
        if not true_ranges:
            return Decimal("0")
        return sum(true_ranges, Decimal("0")) / Decimal(len(true_ranges))


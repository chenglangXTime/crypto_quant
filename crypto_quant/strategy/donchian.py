"""Donchian channel momentum breakout strategy."""

from __future__ import annotations

from collections import deque
from decimal import Decimal

from crypto_quant.data.models import KlineData
from crypto_quant.enums import Side, SignalIntent
from crypto_quant.strategy.base import BaseStrategy
from crypto_quant.strategy.signals import SignalData


class DonchianMomentumStrategy(BaseStrategy):
    """20-period Donchian channel breakout strategy."""

    def __init__(self, strategy_id: str, parameters: dict[str, object]) -> None:
        super().__init__(strategy_id, parameters)
        self.symbol = str(parameters.get("symbol", "BTC/USDT"))
        self.window = int(parameters.get("window", 20))
        self.target_notional = Decimal(str(parameters.get("target_notional", "1000")))
        self.quantity = _optional_decimal(parameters.get("quantity"))
        self.strength = Decimal(str(parameters.get("strength", "1")))
        self._highs: deque[Decimal] = deque(maxlen=self.window)
        self._lows: deque[Decimal] = deque(maxlen=self.window)
        self._in_position = False

    async def on_bar(self, bar: KlineData) -> None:
        """Generate entry and exit signals from Donchian channels.

        Args:
            bar: Latest OHLCV bar.
        """
        if bar.symbol != self.symbol:
            return
        if len(self._highs) >= self.window:
            channel_high = max(self._highs)
            channel_low = min(self._lows)
            if bar.close > channel_high and not self._in_position:
                await self._emit(bar, Side.BUY, SignalIntent.ENTER, "donchian_breakout")
                self._in_position = True
            elif bar.close < channel_low and self._in_position:
                await self._emit(bar, Side.SELL, SignalIntent.EXIT, "donchian_channel_exit")
                self._in_position = False
        self._highs.append(bar.high)
        self._lows.append(bar.low)

    async def _emit(self, bar: KlineData, side: Side, intent: SignalIntent, reason: str) -> None:
        signal = SignalData(
            strategy_id=self.strategy_id,
            symbol=bar.symbol,
            side=side,
            intent=intent,
            timestamp=bar.timestamp,
            strength=self.strength,
            quantity=self.quantity,
            target_notional=self.target_notional if self.quantity is None else None,
            reason=reason,
        )
        await self.emit_signal(signal)


def _optional_decimal(value: object | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


"""Market state identification engine."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any


class MarketState(Enum):
    """Discrete market regime classification."""

    UPTREND = "上升趋势"
    DOWNTREND = "下降趋势"
    CONSOLIDATION = "震荡整理"
    HIGH_VOLATILITY = "高波动风险"
    INSUFFICIENT_DATA = "数据不足"


class VolatilityLevel(Enum):
    """Volatility classification."""

    LOW = "低"
    NORMAL = "正常"
    HIGH = "高"
    EXTREME = "极高"


@dataclass(frozen=True)
class MarketStateResult:
    """Result of market state analysis for a single symbol."""

    symbol: str
    state: MarketState
    confidence: Decimal  # 0.0 - 1.0
    trend_direction: str  # "up", "down", "sideways"
    volatility: VolatilityLevel
    volatility_pct: Decimal  # ATR / close as percentage
    support_level: Decimal | None
    resistance_level: Decimal | None
    regime_duration_bars: int  # How long current regime has persisted
    data_quality: str  # "good", "stale", "insufficient"


@dataclass(frozen=True)
class MultiSymbolState:
    """Aggregated market state across multiple symbols."""

    states: dict[str, MarketStateResult]
    overall_sentiment: str  # "bullish", "bearish", "mixed", "neutral"
    risk_level: str  # "low", "moderate", "high", "extreme"
    correlation_warning: bool
    timestamp: Any  # datetime or str


class MarketStateEngine:
    """Identify market regime using multi-timeframe analysis."""

    def __init__(
        self,
        *,
        donchian_window_1h: int = 20,
        donchian_window_4h: int = 18,
        donchian_window_1d: int = 7,
        volatility_period: int = 14,
        consolidation_threshold: Decimal = Decimal("0.03"),  # 3% channel width
        high_volatility_threshold: Decimal = Decimal("0.05"),  # 5% daily ATR
    ) -> None:
        self.donchian_window_1h = donchian_window_1h
        self.donchian_window_4h = donchian_window_4h
        self.donchian_window_1d = donchian_window_1d
        self.volatility_period = volatility_period
        self.consolidation_threshold = consolidation_threshold
        self.high_volatility_threshold = high_volatility_threshold

    def analyze(
        self,
        symbol: str,
        bars_1h: list[Any],
        bars_4h: list[Any],
        bars_1d: list[Any],
    ) -> MarketStateResult:
        """Analyze market state from multi-timeframe bars.

        Args:
            symbol: Trading pair.
            bars_1h: 1-hour OHLCV bars.
            bars_4h: 4-hour OHLCV bars.
            bars_1d: 1-day OHLCV bars.

        Returns:
            Market state classification with metadata.
        """
        # Check data sufficiency
        min_1h = self.donchian_window_1h + 1
        min_4h = self.donchian_window_4h + 1
        min_1d = self.donchian_window_1d + 1

        if len(bars_1h) < min_1h or len(bars_4h) < min_4h or len(bars_1d) < min_1d:
            return self._insufficient_data(symbol, bars_1h)

        latest = bars_1h[-1]
        close = latest.close

        # Calculate Donchian channels for each timeframe
        ch_1h = self._donchian_channel(bars_1h, self.donchian_window_1h)
        ch_4h = self._donchian_channel(bars_4h, self.donchian_window_4h)
        ch_1d = self._donchian_channel(bars_1d, self.donchian_window_1d)

        # Calculate ATR-based volatility
        atr = self._atr(bars_1h, self.volatility_period)
        vol_pct = atr / close if close > 0 else Decimal("0")

        # Classify volatility
        volatility = self._classify_volatility(vol_pct)

        # Determine trend direction from higher timeframes
        trend_4h = self._trend_direction(bars_4h, ch_4h)
        trend_1d = self._trend_direction(bars_1d, ch_1d)

        # Primary state determination
        state, confidence = self._determine_state(
            close, ch_1h, ch_4h, ch_1d, trend_4h, trend_1d, vol_pct, volatility
        )

        # Count regime duration
        regime_duration = self._count_regime_duration(bars_1h, state)

        return MarketStateResult(
            symbol=symbol,
            state=state,
            confidence=confidence,
            trend_direction=trend_4h,  # Use 4h as primary trend
            volatility=volatility,
            volatility_pct=vol_pct,
            support_level=ch_1h["low"],
            resistance_level=ch_1h["high"],
            regime_duration_bars=regime_duration,
            data_quality="good",
        )

    def _donchian_channel(self, bars: list[Any], window: int) -> dict[str, Decimal]:
        """Calculate Donchian channel from bars."""
        if len(bars) < window + 1:
            return {"high": Decimal("0"), "low": Decimal("0"), "width": Decimal("0")}
        history = bars[-(window + 1) : -1]
        high = max(bar.high for bar in history)
        low = min(bar.low for bar in history)
        mid = (high + low) / Decimal("2")
        width = (high - low) / mid if mid > 0 else Decimal("0")
        return {"high": high, "low": low, "mid": mid, "width": width}

    def _atr(self, bars: list[Any], period: int) -> Decimal:
        """Calculate Average True Range."""
        if len(bars) < period + 1:
            return Decimal("0")
        trs: list[Decimal] = []
        for i in range(-period, 0):
            bar = bars[i]
            prev = bars[i - 1]
            tr1 = bar.high - bar.low
            tr2 = abs(bar.high - prev.close)
            tr3 = abs(bar.low - prev.close)
            trs.append(max(tr1, tr2, tr3))
        return sum(trs, Decimal("0")) / Decimal(str(len(trs)))

    def _classify_volatility(self, vol_pct: Decimal) -> VolatilityLevel:
        if vol_pct >= self.high_volatility_threshold:
            return VolatilityLevel.EXTREME
        if vol_pct >= Decimal("0.035"):
            return VolatilityLevel.HIGH
        if vol_pct >= Decimal("0.015"):
            return VolatilityLevel.NORMAL
        return VolatilityLevel.LOW

    def _trend_direction(self, bars: list[Any], channel: dict[str, Decimal]) -> str:
        """Determine trend direction from bars and channel."""
        if len(bars) < 2:
            return "sideways"
        close = bars[-1].close

        # Use higher timeframe channel for trend
        if close > channel["high"]:
            return "up"
        if close < channel["low"]:
            return "down"
        # Inside channel - check momentum
        if len(bars) >= 5:
            ma5 = sum(b.close for b in bars[-5:]) / Decimal("5")
            if close > ma5:
                return "up"
            if close < ma5:
                return "down"
        return "sideways"

    def _determine_state(
        self,
        close: Decimal,
        ch_1h: dict[str, Decimal],
        ch_4h: dict[str, Decimal],
        ch_1d: dict[str, Decimal],
        trend_4h: str,
        trend_1d: str,
        vol_pct: Decimal,
        volatility: VolatilityLevel,
    ) -> tuple[MarketState, Decimal]:
        """Determine primary market state and confidence."""

        # Short-term 1h volatility is a risk override, not a direction vote.
        # Evaluate it first so an aligned higher-timeframe trend cannot hide
        # an immediate volatility hazard.
        if volatility in (VolatilityLevel.HIGH, VolatilityLevel.EXTREME):
            confidence = Decimal("0.7") if volatility == VolatilityLevel.HIGH else Decimal("0.85")
            return MarketState.HIGH_VOLATILITY, confidence

        # Aligned 4h/1d direction defines the regime. The 1h series can only
        # adjust confidence/timing; it cannot reverse or neutralize direction.
        if trend_4h == trend_1d == "up":
            confidence = (
                Decimal("0.85")
                if close > ch_1h["high"]
                else Decimal("0.75")
            )
            return MarketState.UPTREND, confidence
        if trend_4h == trend_1d == "down":
            confidence = (
                Decimal("0.85")
                if close < ch_1h["low"]
                else Decimal("0.75")
            )
            return MarketState.DOWNTREND, confidence

        # Narrow channels imply consolidation only when higher timeframes do
        # not agree on direction.
        avg_width = (
            ch_1h["width"] + ch_4h["width"] + ch_1d["width"]
        ) / Decimal("3")
        if avg_width < self.consolidation_threshold:
            return MarketState.CONSOLIDATION, Decimal("0.75")

        # Determine trend from multi-timeframe alignment
        # Count bullish/bearish signals
        bullish_signals = 0
        total_signals = 0

        # 1h breakout
        if close > ch_1h["high"]:
            bullish_signals += 1
        elif close < ch_1h["low"]:
            pass  # bearish
        total_signals += 1

        # 4h trend
        if trend_4h == "up":
            bullish_signals += 2  # Higher weight
        elif trend_4h == "down":
            pass
        total_signals += 2

        # 1d trend
        if trend_1d == "up":
            bullish_signals += 2
        elif trend_1d == "down":
            pass
        total_signals += 2

        # Price relative to 1d channel
        if close > ch_1d["high"]:
            bullish_signals += 1
        elif close < ch_1d["low"]:
            pass
        total_signals += 1

        # Calculate confidence based on alignment
        ratio = Decimal(str(bullish_signals)) / Decimal(str(total_signals)) if total_signals > 0 else Decimal("0.5")

        if ratio >= Decimal("0.75"):
            confidence = Decimal("0.6") + ratio * Decimal("0.3")
            return MarketState.UPTREND, min(confidence, Decimal("0.95"))
        elif ratio <= Decimal("0.25"):
            confidence = Decimal("0.6") + (Decimal("1") - ratio) * Decimal("0.3")
            return MarketState.DOWNTREND, min(confidence, Decimal("0.95"))
        else:
            confidence = Decimal("0.5") + abs(ratio - Decimal("0.5")) * Decimal("0.4")
            return MarketState.CONSOLIDATION, min(confidence, Decimal("0.75"))

    def _count_regime_duration(self, bars: list[Any], current_state: MarketState) -> int:
        """Count how many bars the current regime has persisted."""
        if len(bars) < 10:
            return 0
        # Simplified: just return recent bar count as proxy
        # A full implementation would track state transitions
        return min(len(bars), 20)

    def _insufficient_data(self, symbol: str, bars: list[Any]) -> MarketStateResult:
        return MarketStateResult(
            symbol=symbol,
            state=MarketState.INSUFFICIENT_DATA,
            confidence=Decimal("0"),
            trend_direction="unknown",
            volatility=VolatilityLevel.NORMAL,
            volatility_pct=Decimal("0"),
            support_level=None,
            resistance_level=None,
            regime_duration_bars=0,
            data_quality="insufficient",
        )

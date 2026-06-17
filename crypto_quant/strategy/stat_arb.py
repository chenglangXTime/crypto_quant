"""Cointegration-based statistical arbitrage strategy."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from math import log
from typing import Any

import numpy as np

from crypto_quant.data.models import KlineData
from crypto_quant.enums import Side, SignalIntent
from crypto_quant.strategy.base import BaseStrategy
from crypto_quant.strategy.signals import SignalData


@dataclass(frozen=True, slots=True)
class PairStats:
    """Cointegration diagnostics for a pair."""

    hedge_ratio: float
    intercept: float
    adf_t_stat: float
    adf_p_value: float
    half_life: float
    z_score: float
    is_cointegrated: bool


class CointegrationAnalyzer:
    """Analyze pair cointegration and mean reversion speed."""

    def analyze(self, y: list[float], x: list[float]) -> PairStats:
        """Compute hedge ratio, ADF statistic, half-life, and z-score.

        Args:
            y: Dependent price series.
            x: Independent price series.

        Returns:
            Pair diagnostics. The p-value is a deterministic approximation used
            when statsmodels is not part of the deployment.
        """
        if len(y) != len(x) or len(y) < 20:
            raise ValueError("Cointegration analysis requires equal series with at least 20 points.")
        x_arr = np.asarray(x, dtype=float)
        y_arr = np.asarray(y, dtype=float)
        design = np.column_stack([x_arr, np.ones_like(x_arr)])
        hedge_ratio, intercept = np.linalg.lstsq(design, y_arr, rcond=None)[0]
        residuals = y_arr - (hedge_ratio * x_arr + intercept)
        adf_t_stat = self._adf_t_stat(residuals)
        p_value = min(1.0, float(np.exp(-abs(adf_t_stat))))
        half_life = self._half_life(residuals)
        z_score = self._z_score(residuals)
        return PairStats(
            hedge_ratio=float(hedge_ratio),
            intercept=float(intercept),
            adf_t_stat=adf_t_stat,
            adf_p_value=p_value,
            half_life=half_life,
            z_score=z_score,
            is_cointegrated=adf_t_stat < -2.86 and half_life > 0,
        )

    def _adf_t_stat(self, residuals: np.ndarray[Any, Any]) -> float:
        lagged = residuals[:-1]
        delta = np.diff(residuals)
        design = np.column_stack([lagged, np.ones_like(lagged)])
        beta, _ = np.linalg.lstsq(design, delta, rcond=None)[0]
        fitted = design @ np.array([beta, _])
        errors = delta - fitted
        denom = np.sqrt(np.sum(errors**2) / max(len(delta) - 2, 1))
        x_var = np.sum((lagged - np.mean(lagged)) ** 2)
        if denom == 0 or x_var == 0:
            return 0.0
        standard_error = denom / np.sqrt(x_var)
        return float(beta / standard_error)

    def _half_life(self, residuals: np.ndarray[Any, Any]) -> float:
        lagged = residuals[:-1]
        delta = np.diff(residuals)
        design = np.column_stack([lagged, np.ones_like(lagged)])
        beta, _ = np.linalg.lstsq(design, delta, rcond=None)[0]
        if beta >= 0:
            return float("inf")
        return float(-log(2) / beta)

    def _z_score(self, residuals: np.ndarray[Any, Any]) -> float:
        std = float(np.std(residuals))
        if std == 0:
            return 0.0
        return float((residuals[-1] - np.mean(residuals)) / std)


class PairTradingStrategy(BaseStrategy):
    """Cointegration pair trading strategy with isolated state."""

    def __init__(self, strategy_id: str, parameters: dict[str, Any]) -> None:
        super().__init__(strategy_id, parameters)
        self.symbol_y = str(parameters["symbol_y"])
        self.symbol_x = str(parameters["symbol_x"])
        self.lookback = int(parameters.get("lookback", 120))
        self.entry_z = float(parameters.get("entry_z", 2.0))
        self.exit_z = float(parameters.get("exit_z", 0.5))
        self.target_notional = Decimal(str(parameters.get("target_notional", "1000")))
        self.analyzer = CointegrationAnalyzer()
        self._prices: dict[str, list[float]] = {self.symbol_y: [], self.symbol_x: []}
        self._position_state = 0

    async def on_bar(self, bar: KlineData) -> None:
        """Handle pair bars and emit spread reversion signals.

        Args:
            bar: Latest OHLCV bar for either leg.
        """
        if bar.symbol not in self._prices:
            return
        prices = self._prices[bar.symbol]
        prices.append(float(bar.close))
        if len(prices) > self.lookback:
            del prices[:-self.lookback]
        if min(len(values) for values in self._prices.values()) < self.lookback:
            return
        stats = self.analyzer.analyze(self._prices[self.symbol_y], self._prices[self.symbol_x])
        if not stats.is_cointegrated:
            return
        await self._trade_from_zscore(bar, stats)

    async def _trade_from_zscore(self, bar: KlineData, stats: PairStats) -> None:
        if stats.z_score > self.entry_z and self._position_state >= 0:
            await self._emit_pair(bar, Side.SELL, Side.BUY, "spread_short")
            self._position_state = -1
        elif stats.z_score < -self.entry_z and self._position_state <= 0:
            await self._emit_pair(bar, Side.BUY, Side.SELL, "spread_long")
            self._position_state = 1
        elif abs(stats.z_score) < self.exit_z and self._position_state != 0:
            exit_y = Side.SELL if self._position_state > 0 else Side.BUY
            exit_x = Side.BUY if self._position_state > 0 else Side.SELL
            await self._emit_pair(bar, exit_y, exit_x, "spread_exit")
            self._position_state = 0

    async def _emit_pair(self, bar: KlineData, side_y: Side, side_x: Side, reason: str) -> None:
        for symbol, side in ((self.symbol_y, side_y), (self.symbol_x, side_x)):
            await self.emit_signal(
                SignalData(
                    strategy_id=self.strategy_id,
                    symbol=symbol,
                    side=side,
                    intent=SignalIntent.REBALANCE,
                    timestamp=bar.timestamp,
                    target_notional=self.target_notional,
                    reason=reason,
                )
            )


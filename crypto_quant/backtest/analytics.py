"""Backtest performance analytics."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from math import sqrt


@dataclass(frozen=True, slots=True)
class TradeAnalysis:
    """Trade-level analysis summary."""

    win_rate: float
    profit_factor: float
    avg_win: float
    avg_loss: float
    expectancy: float
    tail_loss_p95: float


class PerformanceAnalytics:
    """Calculate portfolio and trade performance statistics."""

    def __init__(self, *, periods_per_year: int = 365 * 24) -> None:
        self.periods_per_year = periods_per_year

    def summarize(
        self,
        equity_curve: list[tuple[datetime, Decimal]],
        trade_pnls: list[Decimal],
    ) -> dict[str, float]:
        """Calculate key performance metrics.

        Args:
            equity_curve: Sequence of timestamp and NAV pairs.
            trade_pnls: Realized trade PnL values.

        Returns:
            Metric dictionary.
        """
        returns = self._returns(equity_curve)
        total_return = self._total_return(equity_curve)
        max_dd = self.max_drawdown(equity_curve)
        trade = self.trade_analysis(trade_pnls)
        return {
            "total_return": total_return,
            "sharpe": self._sharpe(returns),
            "sortino": self._sortino(returns),
            "calmar": self._calmar(total_return, max_dd),
            "max_drawdown": max_dd,
            "win_rate": trade.win_rate,
            "profit_factor": trade.profit_factor,
            "avg_win": trade.avg_win,
            "avg_loss": trade.avg_loss,
            "expectancy": trade.expectancy,
            "tail_loss_p95": trade.tail_loss_p95,
        }

    def max_drawdown(self, equity_curve: list[tuple[datetime, Decimal]]) -> float:
        """Calculate maximum drawdown.

        Args:
            equity_curve: Sequence of timestamp and NAV pairs.

        Returns:
            Maximum drawdown as a positive fraction.
        """
        peak: Decimal | None = None
        max_dd = Decimal("0")
        for _, equity in equity_curve:
            peak = equity if peak is None else max(peak, equity)
            if peak > 0:
                max_dd = max(max_dd, (peak - equity) / peak)
        return float(max_dd)

    def monthly_returns(self, equity_curve: list[tuple[datetime, Decimal]]) -> dict[str, float]:
        """Calculate monthly returns for heatmap rendering.

        Args:
            equity_curve: Sequence of timestamp and NAV pairs.

        Returns:
            Mapping of `YYYY-MM` to monthly return.
        """
        by_month: dict[str, list[Decimal]] = defaultdict(list)
        for timestamp, equity in equity_curve:
            by_month[timestamp.strftime("%Y-%m")].append(equity)
        return {
            month: float((values[-1] - values[0]) / values[0]) if values[0] else 0.0
            for month, values in sorted(by_month.items())
        }

    def benchmark_buy_hold(self, closes: list[Decimal]) -> float:
        """Calculate buy-and-hold return for a price series.

        Args:
            closes: Close prices.

        Returns:
            Buy-and-hold return.
        """
        if len(closes) < 2 or closes[0] == 0:
            return 0.0
        return float((closes[-1] - closes[0]) / closes[0])

    def trade_analysis(self, trade_pnls: list[Decimal]) -> TradeAnalysis:
        """Calculate trade-level statistics.

        Args:
            trade_pnls: Realized PnL values.

        Returns:
            Trade-level analysis.
        """
        if not trade_pnls:
            return TradeAnalysis(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        wins = [float(value) for value in trade_pnls if value > 0]
        losses = [float(value) for value in trade_pnls if value < 0]
        gross_win = sum(wins)
        gross_loss = abs(sum(losses))
        win_rate = len(wins) / len(trade_pnls)
        avg_win = gross_win / len(wins) if wins else 0.0
        avg_loss = sum(losses) / len(losses) if losses else 0.0
        expectancy = sum(float(value) for value in trade_pnls) / len(trade_pnls)
        sorted_losses = sorted(losses)
        tail_loss = sorted_losses[max(0, int(len(sorted_losses) * 0.95) - 1)] if sorted_losses else 0.0
        return TradeAnalysis(
            win_rate=win_rate,
            profit_factor=gross_win / gross_loss if gross_loss else float("inf") if gross_win else 0.0,
            avg_win=avg_win,
            avg_loss=avg_loss,
            expectancy=expectancy,
            tail_loss_p95=tail_loss,
        )

    def _returns(self, equity_curve: list[tuple[datetime, Decimal]]) -> list[float]:
        returns = []
        for (_, previous), (_, current) in zip(equity_curve, equity_curve[1:]):
            if previous != 0:
                returns.append(float((current - previous) / previous))
        return returns

    def _total_return(self, equity_curve: list[tuple[datetime, Decimal]]) -> float:
        if len(equity_curve) < 2 or equity_curve[0][1] == 0:
            return 0.0
        return float((equity_curve[-1][1] - equity_curve[0][1]) / equity_curve[0][1])

    def _sharpe(self, returns: list[float]) -> float:
        if len(returns) < 2:
            return 0.0
        avg = sum(returns) / len(returns)
        variance = sum((value - avg) ** 2 for value in returns) / (len(returns) - 1)
        if variance == 0:
            return 0.0
        return avg / sqrt(variance) * sqrt(self.periods_per_year)

    def _sortino(self, returns: list[float]) -> float:
        downside = [value for value in returns if value < 0]
        if not downside:
            return 0.0
        avg = sum(returns) / len(returns) if returns else 0.0
        downside_dev = sqrt(sum(value**2 for value in downside) / len(downside))
        return avg / downside_dev * sqrt(self.periods_per_year) if downside_dev else 0.0

    def _calmar(self, total_return: float, max_dd: float) -> float:
        if max_dd == 0:
            return 0.0
        return total_return / max_dd


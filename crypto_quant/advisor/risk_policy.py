from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal

from crypto_quant.advisor.config import AdvisorRiskConfig, PortfolioPolicyConfig
from crypto_quant.advisor.data_quality import QualityStatus
from crypto_quant.advisor.signal_fusion import AdviceAction, TradingAdvice
from crypto_quant.data.models import KlineData


@dataclass(frozen=True, slots=True)
class RiskContext:
    current_position_pct: Decimal
    total_crypto_pct: Decimal
    daily_drawdown_pct: Decimal
    max_drawdown_pct: Decimal
    data_status: QualityStatus
    max_pair_correlation: Decimal | None


class RiskPolicy:
    def __init__(
        self,
        portfolio: PortfolioPolicyConfig,
        risk: AdvisorRiskConfig,
    ) -> None:
        self.portfolio = portfolio
        self.risk = risk

    def apply(self, advice: TradingAdvice, context: RiskContext) -> TradingAdvice:
        if context.data_status is not QualityStatus.GOOD:
            action = (
                AdviceAction.HOLD
                if context.current_position_pct > 0
                else AdviceAction.WATCH
            )
            return replace(
                advice,
                action=action,
                target_position_pct=context.current_position_pct,
                confidence=Decimal("0"),
                reason=f"数据质量为 {context.data_status.value}，禁止增加风险敞口",
                risk_level="high",
            )

        breaker = (
            context.daily_drawdown_pct >= self.risk.max_daily_drawdown_pct
            or context.max_drawdown_pct >= self.risk.max_total_drawdown_pct
        )
        if breaker:
            target = context.current_position_pct / Decimal("2")
            action = AdviceAction.REDUCE if target > 0 else AdviceAction.WATCH
            return replace(
                advice,
                action=action,
                target_position_pct=target,
                reason="组合回撤达到熔断阈值，只允许降低风险敞口",
                risk_level="high",
            )

        if (
            context.max_pair_correlation is not None
            and context.max_pair_correlation > self.risk.max_return_correlation
            and advice.target_position_pct > context.current_position_pct
        ):
            action = (
                AdviceAction.HOLD
                if context.current_position_pct > 0
                else AdviceAction.WATCH
            )
            return replace(
                advice,
                action=action,
                target_position_pct=context.current_position_pct,
                reason="BTC/ETH 日收益相关性过高，禁止继续集中加仓",
                risk_level="moderate",
            )

        other_crypto = max(
            Decimal("0"), context.total_crypto_pct - context.current_position_pct
        )
        available = max(
            Decimal("0"), self.portfolio.max_total_crypto_pct - other_crypto
        )
        target = min(
            advice.target_position_pct,
            self.portfolio.max_position_pct,
            available,
        )
        if target < advice.target_position_pct:
            if target > context.current_position_pct:
                action = AdviceAction.INCREASE
            elif target < context.current_position_pct:
                action = AdviceAction.EXIT if target == 0 else AdviceAction.REDUCE
            else:
                action = (
                    AdviceAction.HOLD
                    if context.current_position_pct > 0
                    else AdviceAction.WATCH
                )
            return replace(
                advice,
                action=action,
                target_position_pct=target,
                reason=advice.reason + "；目标仓位已按组合上限收紧",
            )
        return advice


def return_correlation(
    left: list[KlineData],
    right: list[KlineData],
    *,
    lookback: int = 30,
) -> Decimal | None:
    left_by_date = _daily_closes(left)
    right_by_date = _daily_closes(right)
    common_dates = sorted(left_by_date.keys() & right_by_date.keys())
    count = min(len(common_dates), lookback + 1)
    if count < 3:
        return None
    selected_dates = common_dates[-count:]
    left_prices = [left_by_date[date] for date in selected_dates]
    right_prices = [right_by_date[date] for date in selected_dates]
    left_returns = [
        left_prices[index] / left_prices[index - 1] - 1
        for index in range(1, count)
    ]
    right_returns = [
        right_prices[index] / right_prices[index - 1] - 1
        for index in range(1, count)
    ]
    left_mean = sum(left_returns) / len(left_returns)
    right_mean = sum(right_returns) / len(right_returns)
    covariance = sum(
        (left_value - left_mean) * (right_value - right_mean)
        for left_value, right_value in zip(left_returns, right_returns, strict=True)
    )
    left_var = sum((value - left_mean) ** 2 for value in left_returns)
    right_var = sum((value - right_mean) ** 2 for value in right_returns)
    if left_var == 0 or right_var == 0:
        return None
    return Decimal(str(covariance / (left_var * right_var) ** 0.5))


def _daily_closes(bars: list[KlineData]) -> dict[date, float]:
    ordered = sorted(bars, key=lambda item: _as_utc(item.timestamp))
    return {
        _as_utc(item.timestamp).date(): float(item.close)
        for item in ordered
    }


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)

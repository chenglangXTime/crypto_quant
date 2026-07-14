"""Multi-signal fusion engine for trading advice generation."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any

from crypto_quant.advisor.market_state import MarketState, MarketStateResult


class AdviceAction(Enum):
    """Discrete trading advice actions."""

    WATCH = "观望"
    HOLD = "持有"
    MINOR_ADD = "小幅增加"
    REDUCE = "减仓"
    EXIT = "退出"
    INCREASE = "增加"
    NO_DATA = "数据不足"


@dataclass(frozen=True)
class TradingAdvice:
    """A single trading advice for one symbol."""

    symbol: str
    action: AdviceAction
    confidence: Decimal  # 0.0 - 1.0
    target_position_pct: Decimal  # Suggested position as % of max allocation
    reason: str
    trigger: str
    invalidation_conditions: list[str]
    valid_for_hours: int
    risk_level: str  # "low", "moderate", "high"
    expected_scenarios: list[str]


@dataclass(frozen=True)
class PortfolioAdvice:
    """Complete advice set for a portfolio."""

    timestamp: Any
    symbol_advices: dict[str, TradingAdvice]
    overall_action: str
    cash_ratio_suggestion: Decimal | None
    risk_summary: str
    macro_warnings: list[str]
    next_check_time: Any


class SignalFusionEngine:
    """Fuse multi-timeframe signals into actionable trading advice."""

    def __init__(
        self,
        *,
        max_position_pct: Decimal = Decimal("0.25"),  # Max 25% per symbol
        max_total_crypto_pct: Decimal = Decimal("0.50"),  # Max 50% in crypto
        volatility_reduce_threshold: Decimal = Decimal("0.04"),
        consolidation_reduce_threshold: Decimal = Decimal("0.03"),
        trend_follow_min_confidence: Decimal = Decimal("0.70"),
        high_volatility_threshold: Decimal = Decimal("0.05"),
        cooldown_after_loss_bars: int = 72,  # 3 days of 1h bars
    ) -> None:
        self.max_position_pct = max_position_pct
        self.max_total_crypto_pct = max_total_crypto_pct
        self.volatility_reduce_threshold = volatility_reduce_threshold
        self.consolidation_reduce_threshold = consolidation_reduce_threshold
        self.trend_follow_min_confidence = trend_follow_min_confidence
        self.high_volatility_threshold = high_volatility_threshold
        self.cooldown_after_loss_bars = cooldown_after_loss_bars

    def generate_advice(
        self,
        symbol: str,
        market_state: MarketStateResult,
        current_position_pct: Decimal,  # Current position as % of NAV
        bars_1h: list[Any],
        bars_4h: list[Any],
        bars_1d: list[Any],
        recent_pnl: list[Decimal] | None = None,
    ) -> TradingAdvice:
        """Generate trading advice for a single symbol.

        Args:
            symbol: Trading pair.
            market_state: Current market state analysis.
            current_position_pct: Current position as % of portfolio NAV.
            bars_1h: 1h bars for signal calculation.
            bars_4h: 4h bars.
            bars_1d: 1d bars.
            recent_pnl: Recent trade PnLs for cooldown check.

        Returns:
            Trading advice with full explanation.
        """
        if market_state.state == MarketState.INSUFFICIENT_DATA:
            return TradingAdvice(
                symbol=symbol,
                action=AdviceAction.NO_DATA,
                confidence=Decimal("0"),
                target_position_pct=current_position_pct,
                reason="数据不足以做出判断",
                trigger="数据不足",
                invalidation_conditions=["数据恢复"],
                valid_for_hours=24,
                risk_level="unknown",
                expected_scenarios=["等待更多数据"],
            )

        # Check cooldown from recent losses
        if recent_pnl and self._in_cooldown(recent_pnl):
            return self._cooldown_advice(symbol, current_position_pct, market_state)

        # Check high volatility - always reduce/exposure caution
        if market_state.state == MarketState.HIGH_VOLATILITY:
            return self._high_volatility_advice(symbol, current_position_pct, market_state)

        # Route by market state
        if market_state.state == MarketState.UPTREND:
            if market_state.confidence < self.trend_follow_min_confidence:
                return TradingAdvice(
                    symbol=symbol,
                    action=self._inactive_action(current_position_pct),
                    confidence=market_state.confidence,
                    target_position_pct=current_position_pct,
                    reason="上升趋势置信度未达到配置阈值，等待高周期进一步确认",
                    trigger=(
                        f"趋势置信度{market_state.confidence:.0%} < "
                        f"阈值{self.trend_follow_min_confidence:.0%}"
                    ),
                    invalidation_conditions=["趋势置信度达到配置阈值"],
                    valid_for_hours=48,
                    risk_level="moderate",
                    expected_scenarios=["等待趋势确认"],
                )
            return self._uptrend_advice(symbol, current_position_pct, market_state, bars_1h, bars_4h)

        if market_state.state == MarketState.DOWNTREND:
            return self._downtrend_advice(symbol, current_position_pct, market_state)

        if market_state.state == MarketState.CONSOLIDATION:
            return self._consolidation_advice(symbol, current_position_pct, market_state, bars_1h, bars_4h)

        # Fallback
        return TradingAdvice(
            symbol=symbol,
            action=self._inactive_action(current_position_pct),
            confidence=Decimal("0.5"),
            target_position_pct=current_position_pct,
            reason="市场状态不明确，建议观望",
            trigger="状态模糊",
            invalidation_conditions=["市场状态明确化"],
            valid_for_hours=72,
            risk_level="moderate",
            expected_scenarios=["继续观望等待信号"],
        )

    def _uptrend_advice(
        self,
        symbol: str,
        current_position_pct: Decimal,
        state: MarketStateResult,
        bars_1h: list[Any],
        bars_4h: list[Any],
    ) -> TradingAdvice:
        """Generate advice in uptrend regime."""
        confidence = state.confidence

        # Check if already near max position
        if current_position_pct >= self.max_position_pct * Decimal("0.9"):
            return TradingAdvice(
                symbol=symbol,
                action=AdviceAction.HOLD,
                confidence=confidence,
                target_position_pct=current_position_pct,
                reason=f"上升趋势明确（置信度{float(confidence)*100:.0f}%），但已接近仓位上限{float(self.max_position_pct)*100:.0f}%，建议持有",
                trigger=f"4h级别上升趋势 + 置信度{float(confidence)*100:.0f}%",
                invalidation_conditions=[
                    f"价格跌破4h支撑位{state.support_level:.2f}",
                    "波动率急剧上升",
                    f"连续3根{state.symbol.split('/')[0]}阴线",
                ],
                valid_for_hours=72,
                risk_level="moderate",
                expected_scenarios=[
                    "趋势延续，继续持仓获利",
                    "高位震荡，触发减仓信号",
                    "假突破回落，触发止损",
                ],
            )

        # Check if breakout is fresh or extended
        bars_since_breakout = self._bars_since_breakout(bars_4h, "up")
        if bars_since_breakout <= 2:
            # Fresh breakout - caution about chasing
            target = min(
                current_position_pct + Decimal("0.05"),
                self.max_position_pct,
            )
            return TradingAdvice(
                symbol=symbol,
                action=AdviceAction.MINOR_ADD if target > current_position_pct else AdviceAction.HOLD,
                confidence=confidence * Decimal("0.85"),
                target_position_pct=target,
                reason=f"上升趋势确认，但刚突破不久（{bars_since_breakout}根K线），避免追高风险，仅小幅加仓",
                trigger=f"4h突破 + 持续{bars_since_breakout}根K线",
                invalidation_conditions=[
                    f"价格回测跌破{state.support_level:.2f}",
                    "成交量萎缩",
                    "4h收盘价回到通道内",
                ],
                valid_for_hours=72,
                risk_level="moderate",
                expected_scenarios=[
                    "突破确认，趋势延续",
                    "回测支撑后反弹",
                    "假突破，回到震荡",
                ],
            )

        # Established uptrend
        target = min(
            current_position_pct + Decimal("0.10"),
            self.max_position_pct,
        )
        return TradingAdvice(
            symbol=symbol,
            action=AdviceAction.INCREASE if target > current_position_pct else AdviceAction.HOLD,
            confidence=confidence,
            target_position_pct=target,
            reason=f"上升趋势明确且已持续{bars_since_breakout}根K线，可考虑加仓至{float(target)*100:.0f}%",
            trigger=f"4h上升趋势确立 + 持续{bars_since_breakout}根K线",
            invalidation_conditions=[
                f"价格跌破4h支撑位{state.support_level:.2f}",
                "日回撤达2%",
                "波动率上升至极高水平",
            ],
            valid_for_hours=72,
            risk_level="moderate",
            expected_scenarios=[
                "趋势延续，仓位获利",
                "高位震荡，考虑分批减仓",
                "趋势反转，触发全面退出",
            ],
        )

    def _downtrend_advice(
        self,
        symbol: str,
        current_position_pct: Decimal,
        state: MarketStateResult,
    ) -> TradingAdvice:
        """Generate advice in downtrend regime."""
        if current_position_pct <= Decimal("0.02"):
            return TradingAdvice(
                symbol=symbol,
                action=(
                    AdviceAction.EXIT
                    if current_position_pct > 0
                    else AdviceAction.WATCH
                ),
                confidence=state.confidence,
                target_position_pct=Decimal("0"),
                reason="下降趋势明确，但已清仓或接近空仓，保持观望",
                trigger=f"4h下降趋势 + 置信度{float(state.confidence)*100:.0f}%",
                invalidation_conditions=[
                    f"价格突破4h阻力位{state.resistance_level:.2f}",
                    "成交量放大+阳线反转形态",
                ],
                valid_for_hours=72,
                risk_level="low",
                expected_scenarios=[
                    "趋势延续，空仓避险正确",
                    "止跌企稳，等待入场信号",
                    "假跌破，快速反弹",
                ],
            )

        # Have position in downtrend - reduce
        target = max(current_position_pct / Decimal("2"), Decimal("0"))
        return TradingAdvice(
            symbol=symbol,
            action=AdviceAction.REDUCE,
            confidence=state.confidence,
            target_position_pct=target,
            reason=f"下降趋势明确（置信度{float(state.confidence)*100:.0f}%），建议减仓至{float(target)*100:.0f}%以控制风险",
            trigger=f"4h下降 + 持仓{float(current_position_pct)*100:.0f}%",
            invalidation_conditions=[
                f"价格突破{state.resistance_level:.2f}",
                "出现明确底部结构",
            ],
            valid_for_hours=48,
            risk_level="high",
            expected_scenarios=[
                "趋势延续，减仓避免更大损失",
                "止跌反弹，可能过早减仓",
                "加速下跌，需考虑全部退出",
            ],
        )

    def _consolidation_advice(
        self,
        symbol: str,
        current_position_pct: Decimal,
        state: MarketStateResult,
        bars_1h: list[Any],
        bars_4h: list[Any],
    ) -> TradingAdvice:
        """Generate advice in consolidation regime."""
        # In consolidation, the default advice is HOLD
        # Only act on clear breakout signals

        # Check for impending breakout
        breakout_proximity = self._breakout_proximity(bars_1h, state)

        if breakout_proximity == "near_resistance" and current_position_pct > Decimal("0.05"):
            # Near resistance with position - consider partial profit
            return TradingAdvice(
                symbol=symbol,
                action=AdviceAction.REDUCE,
                confidence=Decimal("0.55"),
                target_position_pct=current_position_pct * Decimal("0.7"),
                reason=f"震荡整理中，价格接近阻力位{state.resistance_level:.2f}，建议部分获利了结",
                trigger="接近震荡区间上沿",
                invalidation_conditions=[
                    f"突破{state.resistance_level:.2f}且成交量放大",
                    f"跌破{state.support_level:.2f}",
                ],
                valid_for_hours=72,
                risk_level="moderate",
                expected_scenarios=[
                    "突破失败，回落到区间",
                    "成功突破，进入上升趋势",
                    "继续震荡",
                ],
            )

        if breakout_proximity == "near_support" and current_position_pct < Decimal("0.05"):
            # Near support with little/no position - minor add
            return TradingAdvice(
                symbol=symbol,
                action=AdviceAction.MINOR_ADD,
                confidence=Decimal("0.50"),
                target_position_pct=Decimal("0.05"),
                reason=f"震荡整理中，价格接近支撑位{state.support_level:.2f}，可试探性建仓",
                trigger="接近震荡区间下沿",
                invalidation_conditions=[
                    f"跌破{state.support_level:.2f}",
                    f"反弹至{state.resistance_level:.2f}且无力突破",
                ],
                valid_for_hours=72,
                risk_level="moderate",
                expected_scenarios=[
                    "支撑位反弹",
                    "跌破支撑，进入下跌",
                    "继续震荡",
                ],
            )

        # Default: hold in consolidation
        return TradingAdvice(
            symbol=symbol,
            action=self._inactive_action(current_position_pct),
            confidence=Decimal("0.5"),
            target_position_pct=current_position_pct,
            reason=f"市场处于震荡整理阶段（{state.regime_duration_bars}根K线），暂无明确方向，建议观望",
            trigger="价格在Donchian通道内，4h/1d无明确趋势",
            invalidation_conditions=[
                f"突破{state.resistance_level:.2f}",
                f"跌破{state.support_level:.2f}",
                "成交量异常放大",
            ],
            valid_for_hours=72,
            risk_level="low" if current_position_pct < Decimal("0.1") else "moderate",
            expected_scenarios=[
                "继续区间震荡",
                "向上突破，触发加仓",
                "向下突破，触发减仓",
            ],
        )

    def _high_volatility_advice(
        self,
        symbol: str,
        current_position_pct: Decimal,
        state: MarketStateResult,
    ) -> TradingAdvice:
        """Generate advice during high volatility."""
        if state.volatility_pct < self.volatility_reduce_threshold:
            return TradingAdvice(
                symbol=symbol,
                action=self._inactive_action(current_position_pct),
                confidence=state.confidence,
                target_position_pct=current_position_pct,
                reason="波动状态偏高，但尚未达到配置的减仓阈值",
                trigger=(
                    f"波动率={state.volatility_pct:.2%} < "
                    f"减仓阈值{self.volatility_reduce_threshold:.2%}"
                ),
                invalidation_conditions=[
                    f"波动率升至{self.volatility_reduce_threshold:.2%}以上"
                ],
                valid_for_hours=24,
                risk_level="moderate",
                expected_scenarios=["等待波动率确认"],
            )
        target = max(current_position_pct * Decimal("0.5"), Decimal("0"))
        if current_position_pct <= Decimal("0.03"):
            return TradingAdvice(
                symbol=symbol,
                action=(
                    AdviceAction.EXIT
                    if current_position_pct > 0
                    else AdviceAction.WATCH
                ),
                confidence=Decimal("0.75"),
                target_position_pct=Decimal("0"),
                reason=f"波动率极高（{float(state.volatility_pct)*100:.2f}%），且已清仓，保持观望等待企稳",
                trigger=f"波动率={float(state.volatility_pct)*100:.2f}% > 阈值{float(self.high_volatility_threshold)*100:.1f}%",
                invalidation_conditions=[
                    f"波动率回落至{float(self.volatility_reduce_threshold)*100:.1f}%以下",
                    "价格连续3根K线稳定",
                ],
                valid_for_hours=48,
                risk_level="high",
                expected_scenarios=[
                    "波动率回落，恢复正常交易",
                    "剧烈波动继续，空仓避险",
                    "假突破后快速反转",
                ],
            )

        return TradingAdvice(
            symbol=symbol,
            action=AdviceAction.REDUCE,
            confidence=Decimal("0.80"),
            target_position_pct=target,
            reason=f"波动率极高（{float(state.volatility_pct)*100:.2f}%），大幅减仓以控制风险",
            trigger=f"波动率={float(state.volatility_pct)*100:.2f}% > 阈值{float(self.high_volatility_threshold)*100:.1f}%",
            invalidation_conditions=[
                f"波动率回落至{float(self.volatility_reduce_threshold)*100:.1f}%以下",
                "明确趋势确立",
            ],
            valid_for_hours=48,
            risk_level="high",
            expected_scenarios=[
                "波动率回落，重新评估",
                "剧烈波动中损失被控制",
                "过早减仓，错过反弹",
            ],
        )

    def _cooldown_advice(
        self,
        symbol: str,
        current_position_pct: Decimal,
        state: MarketStateResult,
    ) -> TradingAdvice:
        """Generate advice when in loss cooldown."""
        return TradingAdvice(
            symbol=symbol,
            action=self._inactive_action(current_position_pct),
            confidence=Decimal("0.6"),
            target_position_pct=current_position_pct,
            reason="连续亏损后处于冷静期，暂停新增仓位，仅可减仓",
            trigger="连续亏损冷静期",
            invalidation_conditions=[
                f"冷静期结束（{self.cooldown_after_loss_bars}根1h K线）",
                "必须减仓的风险信号",
            ],
            valid_for_hours=72,
            risk_level="moderate",
            expected_scenarios=[
                "冷静期结束，恢复正常评估",
                "继续观望，避免情绪化交易",
            ],
        )

    def _in_cooldown(self, recent_pnl: list[Decimal]) -> bool:
        """Check if in cooldown period after consecutive losses."""
        if self.cooldown_after_loss_bars <= 0 or len(recent_pnl) < 3:
            return False
        return all(pnl < 0 for pnl in recent_pnl[-3:])

    @staticmethod
    def _inactive_action(current_position_pct: Decimal) -> AdviceAction:
        """Return watch for no position and hold for an existing position."""
        return AdviceAction.HOLD if current_position_pct > 0 else AdviceAction.WATCH

    def _bars_since_breakout(self, bars: list[Any], direction: str) -> int:
        """Count bars since last breakout in given direction."""
        if len(bars) < 5:
            return 0
        # Simplified: count recent bars moving in direction
        count = 0
        for bar in reversed(bars):
            if direction == "up" and bar.close > bar.open:
                count += 1
            elif direction == "down" and bar.close < bar.open:
                count += 1
            else:
                break
        return count

    def _breakout_proximity(self, bars: list[Any], state: MarketStateResult) -> str:
        """Check if price is near support or resistance."""
        if not bars or not state.support_level or not state.resistance_level:
            return "middle"
        close = bars[-1].close
        range_ = state.resistance_level - state.support_level
        if range_ <= 0:
            return "middle"
        position = (close - state.support_level) / range_
        if position > Decimal("1") - self.consolidation_reduce_threshold:
            return "near_resistance"
        if position < self.consolidation_reduce_threshold:
            return "near_support"
        return "middle"

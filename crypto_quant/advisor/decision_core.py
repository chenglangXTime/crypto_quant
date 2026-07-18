"""Pure deterministic portfolio-advice decisions shared by live and replay paths."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Mapping, Sequence

from crypto_quant.advisor.config import AgentConfig
from crypto_quant.advisor.data_quality import MarketSeries, QualityStatus
from crypto_quant.advisor.decision_diagnostics import (
    AdvisorDecisionResult,
    SymbolDecisionDiagnostics,
)
from crypto_quant.advisor.market_state import MultiSymbolState
from crypto_quant.advisor.risk_policy import RiskContext, RiskPolicy
from crypto_quant.advisor.signal_fusion import (
    AdviceAction,
    PortfolioAdvice,
    SignalFusionEngine,
    TradingAdvice,
)


@dataclass(frozen=True, slots=True)
class DecisionPortfolioState:
    """Portfolio facts required by the deterministic decision policy."""

    current_positions: Mapping[str, Decimal]
    crypto_ratio: Decimal
    valuation_only_ratio: Decimal
    daily_drawdown_pct: Decimal
    max_drawdown_pct: Decimal
    valuation_available: bool
    held_symbols: frozenset[str]


class AdvisorDecisionCore:
    """Generate portfolio advice without network, filesystem, or account access."""

    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self.fusion_engine = SignalFusionEngine(
            max_position_pct=config.portfolio.max_position_pct,
            max_total_crypto_pct=config.portfolio.max_total_crypto_pct,
            **asdict(config.signal_fusion),
        )
        self.risk_policy = RiskPolicy(config.portfolio, config.risk)

    def generate(
        self,
        *,
        market_states: MultiSymbolState,
        batch: Mapping[str, Mapping[str, MarketSeries]],
        portfolio: DecisionPortfolioState,
        correlation: Decimal | None,
        now: datetime,
        recent_pnls: Sequence[Decimal],
    ) -> PortfolioAdvice:
        """Return structured advice using only supplied deterministic inputs."""
        return self.generate_with_diagnostics(
            market_states=market_states,
            batch=batch,
            portfolio=portfolio,
            correlation=correlation,
            now=now,
            recent_pnls=recent_pnls,
        ).advice

    def generate_with_diagnostics(
        self,
        *,
        market_states: MultiSymbolState,
        batch: Mapping[str, Mapping[str, MarketSeries]],
        portfolio: DecisionPortfolioState,
        correlation: Decimal | None,
        now: datetime,
        recent_pnls: Sequence[Decimal],
    ) -> AdvisorDecisionResult:
        """Return advice and structured facts from one shared decision path."""
        candidates: dict[str, TradingAdvice] = {}
        risk_advices: dict[str, TradingAdvice] = {}
        contexts: dict[str, RiskContext] = {}
        for symbol, state in market_states.states.items():
            series_by_interval = batch[symbol]
            series = [series_by_interval[key] for key in ("1h", "4h", "1d")]
            current_pct = portfolio.current_positions[symbol]
            candidate = self.fusion_engine.generate_advice(
                symbol,
                state,
                current_pct,
                list(series_by_interval["1h"].bars),
                list(series_by_interval["4h"].bars),
                list(series_by_interval["1d"].bars),
                list(recent_pnls),
            )
            context = RiskContext(
                current_position_pct=current_pct,
                total_crypto_pct=portfolio.crypto_ratio,
                daily_drawdown_pct=portfolio.daily_drawdown_pct,
                max_drawdown_pct=portfolio.max_drawdown_pct,
                data_status=(
                    self.combined_quality_status(series)
                    if portfolio.valuation_available
                    else QualityStatus.CONFLICTED
                ),
                max_pair_correlation=correlation,
            )
            candidates[symbol] = candidate
            contexts[symbol] = context
            risk_advices[symbol] = self.risk_policy.apply(candidate, context)

        clamped_advices = self.clamp_portfolio_targets(
            risk_advices,
            portfolio.current_positions,
            portfolio.valuation_only_ratio,
        )
        symbol_advices = clamped_advices
        if not portfolio.valuation_available:
            symbol_advices = {
                symbol: (
                    replace(
                        item,
                        action=AdviceAction.HOLD,
                        target_position_pct=Decimal("0"),
                        reason=(
                            item.reason
                            + "；已持有但当前比例不可估值，保持持有且禁止增加风险"
                        ),
                        trigger="持仓估值 unavailable，等待可信行情恢复",
                    )
                    if symbol in portfolio.held_symbols
                    else item
                )
                for symbol, item in symbol_advices.items()
            }
        cash_suggestion = (
            None
            if not portfolio.valuation_available
            else self.cash_ratio_suggestion(
                symbol_advices,
                portfolio.valuation_only_ratio,
            )
        )
        actions = {advice.action for advice in symbol_advices.values()}
        if actions & {AdviceAction.REDUCE, AdviceAction.EXIT}:
            overall = "防御型"
        elif actions & {AdviceAction.INCREASE, AdviceAction.MINOR_ADD}:
            overall = "积极型"
        else:
            overall = "观望型"

        advice = PortfolioAdvice(
            timestamp=now,
            symbol_advices=symbol_advices,
            overall_action=overall,
            cash_ratio_suggestion=cash_suggestion,
            risk_summary=(
                f"市场情绪: {market_states.overall_sentiment}, "
                f"风险: {market_states.risk_level}"
            ),
            macro_warnings=["宏观信息层：unavailable（未接入，不参与数值决策）"],
            next_check_time=now
            + timedelta(hours=self.config.schedule.event_check_interval_hours),
        )
        diagnostics: dict[str, SymbolDecisionDiagnostics] = {}
        for symbol, final_item in symbol_advices.items():
            context = contexts[symbol]
            candidate = candidates[symbol]
            risk_item = risk_advices[symbol]
            data_veto = context.data_status is not QualityStatus.GOOD
            risk_breaker = (
                not data_veto
                and (
                    context.daily_drawdown_pct
                    >= self.config.risk.max_daily_drawdown_pct
                    or context.max_drawdown_pct
                    >= self.config.risk.max_total_drawdown_pct
                )
            )
            correlation_veto = (
                not data_veto
                and not risk_breaker
                and context.max_pair_correlation is not None
                and context.max_pair_correlation
                > self.config.risk.max_return_correlation
                and candidate.target_position_pct
                > context.current_position_pct
            )
            diagnostics[symbol] = SymbolDecisionDiagnostics(
                symbol=symbol,
                market_state=market_states.states[symbol].state.value,
                action=final_item.action,
                allocation_before=portfolio.current_positions[symbol],
                candidate_target=candidate.target_position_pct,
                risk_target=risk_item.target_position_pct,
                approved_target=final_item.target_position_pct,
                data_veto=data_veto,
                valuation_veto=not portfolio.valuation_available,
                risk_breaker=risk_breaker,
                correlation_veto=correlation_veto,
                portfolio_cap_applied=(
                    clamped_advices[symbol].target_position_pct
                    != risk_item.target_position_pct
                ),
                reason=final_item.reason,
            )
        return AdvisorDecisionResult(advice=advice, symbols=diagnostics)

    def clamp_portfolio_targets(
        self,
        advices: Mapping[str, TradingAdvice],
        current_positions: Mapping[str, Decimal],
        valuation_only_ratio: Decimal,
    ) -> dict[str, TradingAdvice]:
        """Apply one deterministic portfolio-wide cap after per-symbol policy."""
        cap = max(
            Decimal("0"),
            self.config.portfolio.max_total_crypto_pct - valuation_only_ratio,
        )
        total = sum(
            (item.target_position_pct for item in advices.values()),
            Decimal("0"),
        )
        if total <= cap or total <= 0:
            return dict(advices)

        clamped: dict[str, TradingAdvice] = {}
        allocated = Decimal("0")
        symbols = sorted(advices)
        for index, symbol in enumerate(symbols):
            item = advices[symbol]
            if index == len(symbols) - 1:
                target = max(Decimal("0"), cap - allocated)
            else:
                target = item.target_position_pct * cap / total
                allocated += target
            current = current_positions[symbol]
            if target > current:
                action = (
                    AdviceAction.MINOR_ADD
                    if item.action is AdviceAction.MINOR_ADD
                    else AdviceAction.INCREASE
                )
            elif target < current:
                action = AdviceAction.EXIT if target == 0 else AdviceAction.REDUCE
            else:
                action = AdviceAction.HOLD if current > 0 else AdviceAction.WATCH
            clamped[symbol] = replace(
                item,
                action=action,
                target_position_pct=target,
                reason=item.reason + "；目标仓位已按完整组合上限统一收紧",
            )
        return clamped

    def cash_ratio_suggestion(
        self,
        symbol_advices: Mapping[str, TradingAdvice],
        valuation_only_ratio: Decimal,
    ) -> Decimal:
        """Return cash implied by complete strategy and valuation-only exposure."""
        strategy_target = sum(
            (item.target_position_pct for item in symbol_advices.values()),
            Decimal("0"),
        )
        complete_target: Decimal = min(
            self.config.portfolio.max_total_crypto_pct,
            strategy_target + valuation_only_ratio,
        )
        return Decimal("1") - complete_target

    @staticmethod
    def combined_quality_status(series: Sequence[MarketSeries]) -> QualityStatus:
        """Return the most conservative status across all required intervals."""
        for status in (
            QualityStatus.INSUFFICIENT,
            QualityStatus.CONFLICTED,
            QualityStatus.STALE,
        ):
            if any(item.status is status for item in series):
                return status
        return QualityStatus.GOOD

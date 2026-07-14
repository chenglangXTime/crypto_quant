"""Daily brief report generator."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from datetime import datetime, timezone, timedelta

from crypto_quant.advisor.data_quality import MarketSeries
from crypto_quant.advisor.market_state import MarketState, MarketStateResult, MultiSymbolState
from crypto_quant.advisor.signal_fusion import PortfolioAdvice, TradingAdvice


@dataclass(frozen=True)
class DailyBrief:
    """Complete daily investment brief."""

    analysis_run_id: str
    rule_version: str
    timestamp: datetime
    title: str
    market_summary: str
    symbol_sections: list[SymbolBrief]
    portfolio_section: PortfolioBrief
    risk_section: RiskBrief
    action_summary: str
    next_check: datetime
    disclaimer: str


@dataclass(frozen=True)
class SymbolBrief:
    """Brief section for a single symbol."""

    symbol: str
    price: Decimal | None
    data_quality: str
    source: str
    source_timestamp: datetime | None
    quality_by_interval: dict[str, str]
    source_timestamps: dict[str, datetime | None]
    market_state: str
    state_confidence: Decimal
    volatility: str
    advice_action: str
    advice_confidence: Decimal
    trigger: str
    risk_level: str
    target_position: Decimal | None
    current_position: Decimal | None
    key_levels: dict[str, str]
    reason: str
    invalidation: list[str]
    valid_until: datetime


@dataclass(frozen=True, slots=True)
class PortfolioPositionBrief:
    """Valuation-only position information without advice fields."""

    symbol: str
    role: str
    quantity: Decimal
    avg_entry_price: Decimal
    current_price: Decimal | None
    market_value: Decimal | None
    cost_basis: Decimal
    unrealized_pnl: Decimal | None
    position_pct: Decimal | None
    quote_quality: str
    quote_sources: tuple[str, ...]
    quote_timestamp: datetime | None


@dataclass(frozen=True, slots=True)
class PortfolioBrief:
    """Portfolio-level brief information."""

    total_nav: Decimal
    cash_ratio: Decimal
    crypto_ratio: Decimal
    total_unrealized_pnl: Decimal
    total_realized_pnl: Decimal
    max_drawdown_pct: Decimal
    daily_drawdown_pct: Decimal
    days_since_high: int
    position_count: int
    strategy_ratio: Decimal = Decimal("0")
    valuation_only_ratio: Decimal = Decimal("0")
    positions: tuple[PortfolioPositionBrief, ...] = ()
    portfolio_issue_symbols: tuple[str, ...] = ()
    total_crypto_limit_exceeded: bool = False
    strategy_limit_symbols: tuple[str, ...] = ()
    valuation_status: str = "available"
    snapshot_recorded: bool = True


@dataclass(frozen=True)
class RiskBrief:
    """Risk assessment brief."""

    overall_risk_level: str
    active_warnings: list[str]
    circuit_breaker_status: str
    cooldown_status: str
    data_quality_issues: list[str]


class DailyBriefGenerator:
    """Generate human-readable daily investment briefs."""

    def __init__(
        self,
        *,
        max_daily_drawdown_pct: Decimal = Decimal("0.02"),
        max_total_drawdown_pct: Decimal = Decimal("0.08"),
        timezone_offset: int = 8,  # UTC+8 for China
    ) -> None:
        self.max_daily_dd = max_daily_drawdown_pct
        self.max_total_dd = max_total_drawdown_pct
        self.tz_offset = timezone_offset

    def generate(
        self,
        portfolio_advice: PortfolioAdvice,
        market_states: MultiSymbolState,
        portfolio_stats: PortfolioBrief,
        market_series: dict[str, dict[str, MarketSeries]],
        current_positions: dict[str, Decimal | None],
        *,
        analysis_run_id: str,
        rule_version: str,
    ) -> DailyBrief:
        """Generate a complete daily brief.

        Args:
            portfolio_advice: Fused trading advice.
            market_states: Current market states.
            portfolio_stats: Portfolio statistics.
            market_series: Validated market-data batch.
            current_positions: Current position ratios from the batch prices.
            analysis_run_id: Unique identity of the analysis run.
            rule_version: Version of the rules used for the advice.

        Returns:
            Formatted daily brief.
        """
        now = (
            portfolio_advice.timestamp
            if isinstance(portfolio_advice.timestamp, datetime)
            else datetime.now(timezone.utc)
        )
        # Build symbol sections
        symbol_sections = []
        for symbol, advice in portfolio_advice.symbol_advices.items():
            state = market_states.states.get(symbol)
            series_by_interval = market_series.get(symbol, {})
            if state and series_by_interval.get("1h"):
                symbol_sections.append(
                    self._build_symbol_brief(
                        symbol,
                        advice,
                        state,
                        series_by_interval,
                        current_positions[symbol],
                        now,
                    )
                )

        # Build risk section
        risk = self._build_risk_brief(market_states, portfolio_stats, portfolio_advice)

        # Build action summary
        action_summary = self._build_action_summary(portfolio_advice)

        # Market summary
        market_summary = self._build_market_summary(market_states)

        report_tz = timezone(timedelta(hours=self.tz_offset))
        local_now = now.astimezone(report_tz)
        timezone_label = f"UTC{self.tz_offset:+03d}:00"
        return DailyBrief(
            analysis_run_id=analysis_run_id,
            rule_version=rule_version,
            timestamp=now,
            title=(
                f"每日简报 {local_now.strftime('%Y-%m-%d %H:%M')} "
                f"{timezone_label}"
            ),
            market_summary=market_summary,
            symbol_sections=symbol_sections,
            portfolio_section=portfolio_stats,
            risk_section=risk,
            action_summary=action_summary,
            next_check=portfolio_advice.next_check_time if hasattr(portfolio_advice, 'next_check_time') else now,
            disclaimer="本简报仅供个人参考，不构成投资建议。数字资产投资有风险，请根据自身情况独立判断。",
        )

    def _build_symbol_brief(
        self,
        symbol: str,
        advice: TradingAdvice,
        state: MarketStateResult,
        series_by_interval: dict[str, MarketSeries],
        current_position: Decimal | None,
        now: datetime,
    ) -> SymbolBrief:
        """Build brief for a single symbol."""
        # Extract base price from state or default
        series = series_by_interval["1h"]
        status_order = {"good": 0, "stale": 1, "conflicted": 2, "insufficient": 3}
        combined_quality = max(
            (item.status.value for item in series_by_interval.values()),
            key=lambda value: status_order[value],
        )
        raw_price = series.latest_price
        price = (
            raw_price
            if combined_quality == "good"
            and raw_price is not None
            and raw_price.is_finite()
            and raw_price > 0
            else None
        )

        valid_until = now + timedelta(hours=advice.valid_for_hours)

        return SymbolBrief(
            symbol=symbol,
            price=price,
            data_quality=combined_quality,
            source=series.source,
            source_timestamp=series.source_timestamp,
            quality_by_interval={
                interval: item.status.value
                for interval, item in series_by_interval.items()
            },
            source_timestamps={
                interval: item.source_timestamp
                for interval, item in series_by_interval.items()
            },
            market_state=state.state.value,
            state_confidence=state.confidence,
            volatility=state.volatility.value,
            advice_action=advice.action.value,
            advice_confidence=advice.confidence,
            trigger=advice.trigger,
            risk_level=advice.risk_level,
            target_position=(
                advice.target_position_pct if current_position is not None else None
            ),
            current_position=current_position,
            key_levels={
                "支撑": f"{state.support_level:.2f}" if state.support_level else "N/A",
                "阻力": f"{state.resistance_level:.2f}" if state.resistance_level else "N/A",
            },
            reason=advice.reason,
            invalidation=list(advice.invalidation_conditions),
            valid_until=valid_until,
        )

    def _build_risk_brief(
        self,
        market_states: MultiSymbolState,
        portfolio: PortfolioBrief,
        advice: PortfolioAdvice,
    ) -> RiskBrief:
        """Build risk assessment brief."""
        warnings = []
        circuit = "正常"
        cooldown = "未激活"

        if portfolio.valuation_status != "available":
            warnings.append("组合估值 unavailable：缺少可信持仓价格，未写入净值快照")

        # Drawdown warnings
        if portfolio.daily_drawdown_pct >= self.max_daily_dd * Decimal("0.8"):
            warnings.append(f"日回撤接近阈值：{portfolio.daily_drawdown_pct:.2%}")
        if portfolio.daily_drawdown_pct >= self.max_daily_dd:
            circuit = "日回撤熔断激活"
            warnings.append("⚠️ 日回撤熔断触发，仅允许减仓")

        if portfolio.max_drawdown_pct >= self.max_total_dd * Decimal("0.8"):
            warnings.append(f"总回撤接近阈值：{portfolio.max_drawdown_pct:.2%}")
        if portfolio.max_drawdown_pct >= self.max_total_dd:
            circuit = "总回撤熔断激活"
            warnings.append("⚠️ 总回撤熔断触发，进入观望模式")

        # Volatility warnings
        for symbol, state in market_states.states.items():
            if state.state == MarketState.HIGH_VOLATILITY:
                warnings.append(f"{symbol} 波动率极高：{state.volatility_pct:.2%}")

        # Correlation warning
        if market_states.correlation_warning:
            warnings.append("BTC-ETH相关性过高，注意集中度风险")

        # Macro warnings
        warnings.extend(advice.macro_warnings)

        if any(
            item.trigger == "连续亏损冷静期"
            for item in advice.symbol_advices.values()
        ):
            cooldown = "已激活"
            warnings.append("连续亏损冷静期已激活，禁止新增风险敞口")

        data_issues = [
            f"{s.symbol} 数据{s.data_quality}"
            for s in market_states.states.values()
            if s.data_quality != "good"
        ]
        if data_issues:
            warnings.append("行情数据不完整，风险判断保守降级")

        # Determine overall risk level
        risk_level = "低风险"
        if len(warnings) >= 3:
            risk_level = "高风险"
        elif len(warnings) >= 1:
            risk_level = "中等风险"

        if "熔断" in circuit:
            risk_level = "极高风险"
        elif portfolio.valuation_status != "available":
            risk_level = "高风险"
        elif market_states.risk_level == "extreme":
            risk_level = "高风险"
        elif market_states.risk_level == "high" and risk_level == "低风险":
            risk_level = "中等风险"

        return RiskBrief(
            overall_risk_level=risk_level,
            active_warnings=warnings,
            circuit_breaker_status=circuit,
            cooldown_status=cooldown,
            data_quality_issues=data_issues,
        )

    def _build_action_summary(self, advice: PortfolioAdvice) -> str:
        """Summarize overall recommended actions."""
        actions = [a.action.value for a in advice.symbol_advices.values()]
        action_counts: dict[str, int] = {}
        for a in actions:
            action_counts[a] = action_counts.get(a, 0) + 1

        parts = []
        for action, count in sorted(action_counts.items(), key=lambda x: -x[1]):
            parts.append(f"{action}({count})")

        cash_text = (
            f"{advice.cash_ratio_suggestion:.0%}"
            if advice.cash_ratio_suggestion is not None
            else "unavailable"
        )
        return f"整体建议：{', '.join(parts)} | 建议现金比例：{cash_text}"

    def _build_market_summary(self, states: MultiSymbolState) -> str:
        """Build one-line market summary."""
        parts = []
        for symbol, state in states.states.items():
            trend_emoji = {
                "上升趋势": "📈",
                "下降趋势": "📉",
                "震荡整理": "↔️",
                "高波动风险": "⚠️",
                "数据不足": "❓",
            }.get(state.state.value, "")
            parts.append(f"{symbol}: {trend_emoji}{state.state.value}({state.confidence:.0%})")

        sentiment_emoji = {
            "bullish": "🐂",
            "bearish": "🐻",
            "mixed": "🔄",
            "neutral": "⚖️",
        }.get(states.overall_sentiment, "")

        return f"整体情绪: {sentiment_emoji}{states.overall_sentiment} | {' | '.join(parts)}"

    def render_markdown(self, brief: DailyBrief) -> str:
        """Render brief as Markdown."""
        lines = []
        lines.append(f"# {brief.title}")
        lines.append("")
        report_tz = timezone(timedelta(hours=self.tz_offset))
        local_time = brief.timestamp.astimezone(report_tz)
        label = f"UTC{self.tz_offset:+03d}:00"
        lines.append(f"**生成时间**: {local_time.strftime('%Y-%m-%d %H:%M')} {label}")
        lines.append(f"分析运行 ID: `{brief.analysis_run_id}`")
        lines.append(f"规则版本: `{brief.rule_version}`")
        lines.append("")

        # Market Summary
        lines.append("## 📊 市场概览")
        lines.append(brief.market_summary)
        lines.append("")

        # Symbol Sections
        for section in brief.symbol_sections:
            lines.append(f"## {section.symbol}")
            source_time = "N/A"
            if section.source_timestamp is not None:
                timestamp = section.source_timestamp
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=timezone.utc)
                source_time = timestamp.astimezone(timezone.utc).strftime(
                    "%Y-%m-%d %H:%M UTC"
                )
            interval_quality = " · ".join(
                f"{key}:{value}" for key, value in section.quality_by_interval.items()
            )
            interval_times = " · ".join(
                f"{key}:{self._format_utc_timestamp(value)}"
                for key, value in section.source_timestamps.items()
            )
            lines.append(f"数据：{section.data_quality} · {section.source} · {source_time}")
            lines.append(f"- **周期质量**: {interval_quality}")
            lines.append(f"- **周期时间**: {interval_times}")
            lines.append(f"- **当前状态**: {section.market_state} (置信度: {section.state_confidence:.0%})")
            lines.append(f"- **波动率**: {section.volatility}")
            lines.append(f"- **建议动作**: **{section.advice_action}** (置信度: {section.advice_confidence:.0%})")
            target_position = (
                f"{section.target_position:.1%}"
                if section.target_position is not None
                else "unavailable"
            )
            current_position = (
                f"{section.current_position:.1%}"
                if section.current_position is not None
                else "unavailable（已持有，比例未知）"
            )
            lines.append(
                f"- **目标仓位**: {target_position} | 当前仓位: {current_position}"
            )
            lines.append(f"- **关键位**: 支撑 {section.key_levels.get('支撑', 'N/A')} / 阻力 {section.key_levels.get('阻力', 'N/A')}")
            lines.append(f"- **建议依据**: {section.reason}")
            lines.append(f"- **触发条件**: {section.trigger}")
            lines.append(f"- **失效条件**: {'; '.join(section.invalidation) if section.invalidation else '无'}")
            lines.append(f"- **有效期至**: {section.valid_until.strftime('%Y-%m-%d %H:%M')} UTC")
            lines.append("")

        # Portfolio
        p = brief.portfolio_section
        lines.append("## 💼 持仓概况")
        if p.valuation_status == "available":
            lines.append(f"- **总资产**: {p.total_nav:.2f} USDT")
            lines.append(f"- **现金比例**: {p.cash_ratio:.1%}")
            lines.append(f"- **加密仓位**: {p.crypto_ratio:.1%}")
            lines.append(f"- **策略币仓位**: {p.strategy_ratio:.1%}")
            lines.append(f"- **仅估值仓位**: {p.valuation_only_ratio:.1%}")
            lines.append(f"- **未实现盈亏**: {p.total_unrealized_pnl:.2f} USDT")
        else:
            lines.append("- **组合估值**: unavailable（缺少可信持仓价格）")
            if p.portfolio_issue_symbols:
                lines.append(
                    "- **异常估值币种**: " + ", ".join(p.portfolio_issue_symbols)
                )
        lines.append(f"- **已实现盈亏**: {p.total_realized_pnl:.2f} USDT")
        lines.append(f"- **最大回撤**: {p.max_drawdown_pct:.2%} (持续{p.days_since_high}天)")
        lines.append(f"- **日回撤**: {p.daily_drawdown_pct:.2%}")
        lines.append(f"- **净值快照**: {'已记录' if p.snapshot_recorded else '未记录'}")
        if p.positions:
            lines.append("")
            lines.append("山寨币仅计入组合风险，不生成加仓建议。")
            lines.append("")
            lines.append(
                "| 币种 | 角色 | 数量 | 现价 | 市值 | 仓位 | 未实现盈亏 | 行情质量 | 来源 |"
            )
            lines.append("|---|---|---:|---:|---:|---:|---:|---|---|")
            for position in p.positions:
                current_price = (
                    f"{position.current_price:.8f}"
                    if position.current_price is not None
                    else "unavailable"
                )
                market_value = (
                    f"{position.market_value:.2f}"
                    if position.market_value is not None
                    else "unavailable"
                )
                position_pct = (
                    f"{position.position_pct:.1%}"
                    if position.position_pct is not None
                    else "unavailable"
                )
                unrealized = (
                    f"{position.unrealized_pnl:.2f}"
                    if position.unrealized_pnl is not None
                    else "unavailable"
                )
                sources = ",".join(position.quote_sources) or "N/A"
                lines.append(
                    f"| {position.symbol} | {position.role} | "
                    f"{position.quantity} | {current_price} | {market_value} | "
                    f"{position_pct} | {unrealized} | "
                    f"{position.quote_quality} | {sources} |"
                )
            single_source = [
                position.symbol
                for position in p.positions
                if position.quote_quality == "single_source"
            ]
            if single_source:
                lines.append("")
                lines.append(
                    "行情来源提示：以下币种当前仅有单一公共来源："
                    + ", ".join(single_source)
                )
        lines.append("")

        # Risk
        r = brief.risk_section
        lines.append("## ⚠️ 风险评估")
        lines.append(f"- **整体风险等级**: {r.overall_risk_level}")
        lines.append(f"- **熔断状态**: {r.circuit_breaker_status}")
        lines.append(f"- **冷静期**: {r.cooldown_status}")
        if r.active_warnings:
            lines.append("- **活跃警告**:")
            for w in r.active_warnings:
                lines.append(f"  - {w}")
        if r.data_quality_issues:
            lines.append("- **数据质量**:")
            for d in r.data_quality_issues:
                lines.append(f"  - {d}")
        lines.append("")

        # Action Summary
        lines.append("## 🎯 操作建议")
        lines.append(brief.action_summary)
        lines.append("")
        lines.append(f"**下次检查**: {brief.next_check.strftime('%Y-%m-%d %H:%M')} UTC")
        lines.append("")

        # Disclaimer
        lines.append("---")
        lines.append(f"*{brief.disclaimer}*")

        return "\n".join(lines)

    @staticmethod
    def _format_utc_timestamp(value: datetime | None) -> str:
        if value is None:
            return "N/A"
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

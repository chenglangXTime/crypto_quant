"""Investment advisor agent - read-only monitoring and advice."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from crypto_quant.advisor.audit import AuditWriter
from crypto_quant.advisor.config import AgentConfig
from crypto_quant.advisor.daily_brief import (
    DailyBrief,
    DailyBriefGenerator,
    PortfolioBrief,
)
from crypto_quant.advisor.data_quality import (
    MarketDataValidator,
    MarketSeries,
    QualityStatus,
)
from crypto_quant.advisor.market_state import (
    MarketState,
    MarketStateEngine,
    MarketStateResult,
    MultiSymbolState,
)
from crypto_quant.advisor.portfolio_tracker import (
    PortfolioTracker,
    PortfolioValuationError,
)
from crypto_quant.advisor.risk_policy import (
    RiskContext,
    RiskPolicy,
    return_correlation,
)
from crypto_quant.advisor.signal_fusion import (
    AdviceAction,
    PortfolioAdvice,
    SignalFusionEngine,
    TradingAdvice,
)
from crypto_quant.data.models import KlineData
from crypto_quant.data.rest import (
    BinanceSpotMarketData,
    CoinGeckoMarketData,
    CompositeMarketDataService,
    coin_id_from_symbol,
)


class MarketDataService(Protocol):
    """Market-data operations used by the read-only advisor."""

    async def klines(
        self,
        symbol: str,
        interval: str,
        limit: int,
    ) -> list[KlineData]: ...

    async def cross_check_usd(self, coin_id: str) -> dict[str, Any]: ...


class InvestmentAdvisorAgent:
    """Read-only investment advisor agent."""

    def __init__(
        self,
        config: AgentConfig,
        *,
        market_data: MarketDataService | None = None,
        portfolio_tracker: PortfolioTracker | None = None,
        state_dir: Path | None = None,
        audit_writer: AuditWriter | None = None,
    ) -> None:
        self.config = config
        self.market_data = market_data or self._default_market_data()
        self.portfolio = portfolio_tracker or PortfolioTracker(
            state_file=(state_dir or Path("state")) / "advisor_portfolio.json"
        )
        self.audit_writer = audit_writer or AuditWriter(
            (state_dir or Path("state")) / "advisor-runs.jsonl"
        )
        self.market_engine = MarketStateEngine(**asdict(config.market_state))
        self.fusion_engine = SignalFusionEngine(
            max_position_pct=config.portfolio.max_position_pct,
            max_total_crypto_pct=config.portfolio.max_total_crypto_pct,
            **asdict(config.signal_fusion),
        )
        self.data_validator = MarketDataValidator(config.data_quality)
        self.risk_policy = RiskPolicy(config.portfolio, config.risk)
        self.brief_generator = DailyBriefGenerator(
            max_daily_drawdown_pct=config.risk.max_daily_drawdown_pct,
            max_total_drawdown_pct=config.risk.max_total_drawdown_pct,
            timezone_offset=config.timezone_offset,
        )
        self._recent_pnls: list[tuple[datetime, Decimal]] = []
        self._last_report_time: datetime | None = None

    async def run_daily_cycle(self, now: datetime | None = None) -> DailyBrief:
        """Run one daily analysis from one validated market-data batch."""
        cycle_time = now or datetime.now(timezone.utc)
        analysis_run_id = uuid4().hex
        batch = await self._fetch_all_data(cycle_time)
        current_prices = self._extract_current_prices(batch)
        try:
            self.portfolio.validate_prices(current_prices)
        except PortfolioValuationError:
            current_positions = {
                symbol: Decimal("0") for symbol in self.config.symbols
            }
            portfolio_brief = self.portfolio.unavailable_portfolio_brief()
        else:
            current_positions = {
                symbol: self.portfolio.position_pct(symbol, current_prices)
                for symbol in self.config.symbols
            }
            self.portfolio.record_snapshot(current_prices, cycle_time)
            portfolio_brief = self.portfolio.to_portfolio_brief(current_prices)
            portfolio_brief = replace(
                portfolio_brief,
                daily_drawdown_pct=self.portfolio.daily_drawdown(
                    portfolio_brief.total_nav,
                    cycle_time,
                ),
            )

        correlation = self._daily_return_correlation(batch)
        market_states = self._analyze_market_states(
            batch,
            cycle_time,
            correlation,
        )
        advice = self._generate_advice(
            market_states,
            batch,
            current_positions,
            portfolio_brief,
            correlation,
            cycle_time,
        )
        report_positions: dict[str, Decimal | None] = dict(current_positions)
        if portfolio_brief.valuation_status != "available":
            report_positions = {
                symbol: (
                    None
                    if symbol in self.portfolio.manual_positions
                    and self.portfolio.manual_positions[symbol].quantity > 0
                    else Decimal("0")
                )
                for symbol in self.config.symbols
            }
        brief = self.brief_generator.generate(
            advice,
            market_states,
            portfolio_brief,
            batch,
            report_positions,
            analysis_run_id=analysis_run_id,
            rule_version=self.config.rule_version,
        )
        self.audit_writer.append(
            {
                "analysis_run_id": brief.analysis_run_id,
                "as_of": brief.timestamp,
                "rule_version": brief.rule_version,
                "portfolio_nav": (
                    brief.portfolio_section.total_nav
                    if brief.portfolio_section.valuation_status == "available"
                    else None
                ),
                "crypto_ratio": (
                    brief.portfolio_section.crypto_ratio
                    if brief.portfolio_section.valuation_status == "available"
                    else None
                ),
                "portfolio_valuation": {
                    "status": brief.portfolio_section.valuation_status,
                    "snapshot_recorded": brief.portfolio_section.snapshot_recorded,
                },
                "risk_level": brief.risk_section.overall_risk_level,
                "symbols": [
                    {
                        "symbol": item.symbol,
                        "action": item.advice_action,
                        "current_position_pct": item.current_position,
                        "target_position_pct": item.target_position,
                        "data_quality": item.data_quality,
                        "trigger": item.trigger,
                        "risk_level": item.risk_level,
                        "source_timestamp": item.source_timestamp,
                    }
                    for item in brief.symbol_sections
                ],
                "input_summary": [
                    {
                        "symbol": item.symbol,
                        "data_quality": item.data_quality,
                        "source": item.source,
                        "source_timestamp": item.source_timestamp,
                        "quality_by_interval": item.quality_by_interval,
                        "source_timestamps": item.source_timestamps,
                        "latest_price": item.price,
                    }
                    for item in brief.symbol_sections
                ],
            }
        )
        self._last_report_time = cycle_time
        return brief

    async def run_quick_check(
        self,
        symbol: str,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Run a read-only, single-symbol check."""
        if symbol not in self.config.symbols:
            raise ValueError(f"unsupported symbol: {symbol}")
        cycle_time = now or datetime.now(timezone.utc)
        requested_symbols = tuple(
            configured_symbol
            for configured_symbol in self.config.symbols
            if configured_symbol == symbol
            or (
                configured_symbol in self.portfolio.manual_positions
                and self.portfolio.manual_positions[configured_symbol].quantity > 0
            )
        )
        batch = await self._fetch_data(requested_symbols, cycle_time)
        series_by_interval = batch[symbol]
        series = [series_by_interval[key] for key in ("1h", "4h", "1d")]
        combined_status = self._combined_quality_status(series)
        prices = self._extract_current_prices(batch)
        try:
            self.portfolio.validate_prices(prices)
        except PortfolioValuationError:
            valuation_status = "unavailable"
            current_pct = Decimal("0")
            portfolio_brief = self.portfolio.unavailable_portfolio_brief()
            effective_status = QualityStatus.CONFLICTED
        else:
            valuation_status = "available"
            current_pct = self.portfolio.position_pct(symbol, prices)
            portfolio_brief = self.portfolio.to_portfolio_brief(prices)
            effective_status = combined_status
        if combined_status is QualityStatus.GOOD:
            state = self.market_engine.analyze(
                symbol,
                list(series_by_interval["1h"].bars),
                list(series_by_interval["4h"].bars),
                list(series_by_interval["1d"].bars),
            )
        else:
            state = replace(
                self.market_engine.analyze(symbol, [], [], []),
                data_quality=combined_status.value,
            )
        candidate = self.fusion_engine.generate_advice(
            symbol,
            state,
            current_pct,
            list(series_by_interval["1h"].bars),
            list(series_by_interval["4h"].bars),
            list(series_by_interval["1d"].bars),
            self._recent_pnl_values(cycle_time),
        )
        advice = self.risk_policy.apply(
            candidate,
            RiskContext(
                current_position_pct=current_pct,
                total_crypto_pct=portfolio_brief.crypto_ratio,
                daily_drawdown_pct=portfolio_brief.daily_drawdown_pct,
                max_drawdown_pct=portfolio_brief.max_drawdown_pct,
                data_status=effective_status,
                max_pair_correlation=None,
            ),
        )
        raw_price = series_by_interval["1h"].latest_price
        latest_price = (
            raw_price
            if combined_status is QualityStatus.GOOD
            and raw_price is not None
            and raw_price.is_finite()
            and raw_price > 0
            else None
        )
        return {
            "symbol": symbol,
            "price": str(latest_price) if latest_price is not None else None,
            "market_state": state.state.value,
            "confidence": str(state.confidence),
            "volatility": state.volatility.value,
            "advice": advice.action.value,
            "advice_confidence": str(advice.confidence),
            "target_position": str(advice.target_position_pct),
            "reason": advice.reason,
            "trigger": advice.trigger,
            "risk_level": advice.risk_level,
            "valid_for_hours": advice.valid_for_hours,
            "data_quality": combined_status.value,
            "portfolio_valuation": valuation_status,
            "quality_by_interval": {
                interval: item.status.value
                for interval, item in series_by_interval.items()
            },
            "source_timestamps": {
                interval: (
                    item.source_timestamp.isoformat()
                    if item.source_timestamp is not None
                    else None
                )
                for interval, item in series_by_interval.items()
            },
        }

    async def _fetch_all_data(
        self,
        now: datetime,
    ) -> dict[str, dict[str, MarketSeries]]:
        """Fetch every configured series concurrently, then validate once."""
        return await self._fetch_data(self.config.symbols, now)

    async def _fetch_data(
        self,
        symbols: tuple[str, ...],
        now: datetime,
    ) -> dict[str, dict[str, MarketSeries]]:
        """Build one validated batch for the requested Phase-1 symbols."""

        async def fetch(
            symbol: str,
            interval: str,
        ) -> tuple[str, str, list[KlineData], tuple[str, ...]]:
            limit = self.config.data_quality.required_bars[interval]
            try:
                bars = await self.market_data.klines(symbol, interval, limit)
            except Exception:
                bars = []
                return symbol, interval, bars, ("fetch_error",)
            return symbol, interval, bars, ()

        results = await asyncio.gather(
            *(
                fetch(symbol, interval)
                for symbol in symbols
                for interval in self.config.intervals
            )
        )
        batch: dict[str, dict[str, MarketSeries]] = {
            symbol: {} for symbol in symbols
        }
        for symbol, interval, bars, issue_codes in results:
            batch[symbol][interval] = self.data_validator.validate(
                symbol,
                interval,
                bars,
                now=now,
                extra_issue_codes=issue_codes,
            )

        for symbol in symbols:
            coin_id = coin_id_from_symbol(symbol)
            reference_price: Decimal | None = None
            if coin_id is not None:
                try:
                    payload = await self.market_data.cross_check_usd(coin_id)
                    row = payload.get(coin_id) if payload else None
                    if row and row.get("usd") is not None:
                        reference_price = Decimal(str(row["usd"]))
                except Exception:
                    reference_price = None
            batch[symbol]["1h"] = self.data_validator.apply_reference_price(
                batch[symbol]["1h"],
                reference_price,
            )
        return batch

    def _analyze_market_states(
        self,
        batch: dict[str, dict[str, MarketSeries]],
        now: datetime,
        correlation: Decimal | None,
    ) -> MultiSymbolState:
        """Analyze each symbol from the already validated batch."""
        states: dict[str, MarketStateResult] = {}
        for symbol, series_by_interval in batch.items():
            series = [series_by_interval[key] for key in ("1h", "4h", "1d")]
            status = self._combined_quality_status(series)
            if status is not QualityStatus.GOOD:
                state = self.market_engine.analyze(symbol, [], [], [])
                states[symbol] = replace(state, data_quality=status.value)
                continue

            states[symbol] = self.market_engine.analyze(
                symbol,
                list(series_by_interval["1h"].bars),
                list(series_by_interval["4h"].bars),
                list(series_by_interval["1d"].bars),
            )

        usable_states = [
            state
            for state in states.values()
            if state.state is not MarketState.INSUFFICIENT_DATA
        ]
        bullish = sum(state.state is MarketState.UPTREND for state in usable_states)
        bearish = sum(
            state.state is MarketState.DOWNTREND for state in usable_states
        )
        total = len(usable_states)
        if total == 0:
            sentiment = "neutral"
        elif bullish / total >= 0.6:
            sentiment = "bullish"
        elif bearish / total >= 0.6:
            sentiment = "bearish"
        elif bullish and bearish:
            sentiment = "mixed"
        else:
            sentiment = "neutral"

        high_volatility = sum(
            state.state is MarketState.HIGH_VOLATILITY
            for state in states.values()
        )
        unavailable = sum(
            state.state is MarketState.INSUFFICIENT_DATA
            for state in states.values()
        )
        if states and unavailable == len(states):
            risk_level = "extreme"
        elif unavailable:
            risk_level = "high"
        elif states and high_volatility >= len(states) / 2:
            risk_level = "extreme"
        elif high_volatility:
            risk_level = "high"
        elif sentiment == "mixed":
            risk_level = "moderate"
        else:
            risk_level = "low"

        return MultiSymbolState(
            states=states,
            overall_sentiment=sentiment,
            risk_level=risk_level,
            correlation_warning=(
                correlation is not None
                and correlation > self.config.risk.max_return_correlation
            ),
            timestamp=now,
        )

    def _generate_advice(
        self,
        market_states: MultiSymbolState,
        batch: dict[str, dict[str, MarketSeries]],
        current_positions: dict[str, Decimal],
        portfolio_brief: PortfolioBrief,
        correlation: Decimal | None,
        now: datetime,
    ) -> PortfolioAdvice:
        """Generate and risk-filter advice without refetching market data."""
        symbol_advices: dict[str, TradingAdvice] = {}
        for symbol, state in market_states.states.items():
            series_by_interval = batch[symbol]
            series = [series_by_interval[key] for key in ("1h", "4h", "1d")]
            current_pct = current_positions[symbol]
            candidate = self.fusion_engine.generate_advice(
                symbol,
                state,
                current_pct,
                list(series_by_interval["1h"].bars),
                list(series_by_interval["4h"].bars),
                list(series_by_interval["1d"].bars),
                self._recent_pnl_values(now),
            )
            symbol_advices[symbol] = self.risk_policy.apply(
                candidate,
                RiskContext(
                    current_position_pct=current_pct,
                    total_crypto_pct=portfolio_brief.crypto_ratio,
                    daily_drawdown_pct=portfolio_brief.daily_drawdown_pct,
                    max_drawdown_pct=portfolio_brief.max_drawdown_pct,
                    data_status=(
                        self._combined_quality_status(series)
                        if portfolio_brief.valuation_status == "available"
                        else QualityStatus.CONFLICTED
                    ),
                    max_pair_correlation=correlation,
                ),
            )

        symbol_advices = self._clamp_portfolio_targets(
            symbol_advices,
            current_positions,
        )
        if portfolio_brief.valuation_status != "available":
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
                    if symbol in self.portfolio.manual_positions
                    and self.portfolio.manual_positions[symbol].quantity > 0
                    else item
                )
                for symbol, item in symbol_advices.items()
            }
        total_target_crypto = sum(
            (
                advice.target_position_pct
                for advice in symbol_advices.values()
            ),
            Decimal("0"),
        )
        cash_suggestion = (
            None
            if portfolio_brief.valuation_status != "available"
            else max(
                Decimal("0.5"),
                Decimal("1")
                - min(
                    total_target_crypto,
                    self.config.portfolio.max_total_crypto_pct,
                ),
            )
        )
        actions = {advice.action for advice in symbol_advices.values()}
        if actions & {AdviceAction.REDUCE, AdviceAction.EXIT}:
            overall = "防御型"
        elif actions & {AdviceAction.INCREASE, AdviceAction.MINOR_ADD}:
            overall = "积极型"
        else:
            overall = "观望型"

        return PortfolioAdvice(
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

    def _clamp_portfolio_targets(
        self,
        advices: dict[str, TradingAdvice],
        current_positions: dict[str, Decimal],
    ) -> dict[str, TradingAdvice]:
        """Apply one deterministic portfolio-wide cap after per-symbol policy."""
        total = sum(
            (item.target_position_pct for item in advices.values()),
            Decimal("0"),
        )
        cap = self.config.portfolio.max_total_crypto_pct
        if total <= cap or total <= 0:
            return advices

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
                reason=item.reason + "；目标仓位已按组合总上限统一收紧",
            )
        return clamped

    @staticmethod
    def _extract_current_prices(
        batch: dict[str, dict[str, MarketSeries]],
    ) -> dict[str, Decimal]:
        prices: dict[str, Decimal] = {}
        for symbol, series_by_interval in batch.items():
            series = series_by_interval["1h"]
            price = series.latest_price
            if (
                series.status is QualityStatus.GOOD
                and price is not None
                and price.is_finite()
                and price > 0
            ):
                prices[symbol] = price
        return prices

    @staticmethod
    def _combined_quality_status(
        series: list[MarketSeries],
    ) -> QualityStatus:
        for status in (
            QualityStatus.INSUFFICIENT,
            QualityStatus.CONFLICTED,
            QualityStatus.STALE,
        ):
            if any(item.status is status for item in series):
                return status
        return QualityStatus.GOOD

    @staticmethod
    def _daily_return_correlation(
        batch: dict[str, dict[str, MarketSeries]],
    ) -> Decimal | None:
        btc = batch.get("BTC/USDT", {}).get("1d")
        eth = batch.get("ETH/USDT", {}).get("1d")
        if (
            btc is None
            or eth is None
            or btc.status is not QualityStatus.GOOD
            or eth.status is not QualityStatus.GOOD
        ):
            return None
        return return_correlation(list(btc.bars), list(eth.bars))

    @staticmethod
    def _default_market_data() -> CompositeMarketDataService:
        primary = BinanceSpotMarketData()
        coingecko = CoinGeckoMarketData()
        return CompositeMarketDataService(
            primary,
            fallbacks=[],
            coingecko=coingecko,
        )

    def record_trade_result(
        self,
        symbol: str,
        pnl: Decimal,
        timestamp: datetime | None = None,
    ) -> None:
        """Record a trade result for cooldown tracking."""
        del symbol
        recorded_at = timestamp or datetime.now(timezone.utc)
        if recorded_at.tzinfo is None or recorded_at.utcoffset() is None:
            recorded_at = recorded_at.replace(tzinfo=timezone.utc)
        else:
            recorded_at = recorded_at.astimezone(timezone.utc)
        self._recent_pnls.append((recorded_at, pnl))
        self._recent_pnls = self._recent_pnls[-20:]

    def _recent_pnl_values(self, now: datetime) -> list[Decimal]:
        """Return only results inside the configured 1h-bar cooldown window."""
        bars = self.config.signal_fusion.cooldown_after_loss_bars
        if bars <= 0:
            return []
        current = (
            now.replace(tzinfo=timezone.utc)
            if now.tzinfo is None or now.utcoffset() is None
            else now.astimezone(timezone.utc)
        )
        cutoff = current - timedelta(hours=bars)
        return [pnl for timestamp, pnl in self._recent_pnls if timestamp >= cutoff]

    def update_manual_position(
        self,
        symbol: str,
        quantity: Decimal,
        avg_price: Decimal,
    ) -> None:
        """Update a manual position entry."""
        self.portfolio.add_position(symbol, quantity, avg_price)

    def set_cash_balance(self, amount: Decimal) -> None:
        """Set the manual cash balance."""
        self.portfolio.set_cash(amount)

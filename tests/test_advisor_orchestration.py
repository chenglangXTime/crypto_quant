from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import json

import pytest

from crypto_quant.advisor.agent import InvestmentAdvisorAgent
from crypto_quant.advisor.audit import AuditWriter
from crypto_quant.advisor.config import (
    AgentConfig,
    PortfolioPolicyConfig,
    load_agent_config,
)
from crypto_quant.advisor.data_quality import QualityStatus
from crypto_quant.advisor.market_state import MarketState, MarketStateEngine
from crypto_quant.advisor.portfolio_tracker import PortfolioTracker
from crypto_quant.advisor.risk_policy import RiskContext, RiskPolicy
from crypto_quant.advisor.signal_fusion import AdviceAction, TradingAdvice
from crypto_quant.advisor.valuation_quotes import (
    QuoteQuality,
    ValuationQuote,
    ValuationQuoteBatch,
)
from crypto_quant.data.models import KlineData


class FakeMarketData:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.calls: list[tuple[str, str, int]] = []
        self.reference_calls: list[str] = []

    async def klines(
        self,
        symbol: str,
        interval: str,
        limit: int,
    ) -> list[KlineData]:
        self.calls.append((symbol, interval, limit))
        step = {
            "1h": timedelta(hours=1),
            "4h": timedelta(hours=4),
            "1d": timedelta(days=1),
        }[interval]
        base = Decimal("60000") if symbol.startswith("BTC") else Decimal("3000")
        return [
            KlineData(
                timestamp=self.now - step * (limit - 1 - index),
                symbol=symbol,
                exchange="FIXTURE",
                interval=interval,
                open=base + index,
                high=base + index + 2,
                low=base + index - 2,
                close=base + index + 1,
                volume=Decimal("100"),
            )
            for index in range(limit)
        ]

    async def cross_check_usd(self, coin_id: str) -> dict[str, dict[str, str]]:
        self.reference_calls.append(coin_id)
        price = "60035" if coin_id == "bitcoin" else "3035"
        return {coin_id: {"usd": price}}


class FakeValuationQuoteService:
    def __init__(self, quotes: dict[str, ValuationQuote]) -> None:
        self.quotes = quotes
        self.calls: list[tuple[tuple[str, ...], datetime]] = []

    async def fetch(
        self,
        symbols: tuple[str, ...],
        *,
        as_of: datetime,
    ) -> ValuationQuoteBatch:
        self.calls.append((symbols, as_of))
        return ValuationQuoteBatch(
            as_of=as_of,
            quotes={symbol: self.quotes[symbol] for symbol in symbols},
        )


def good_quote(symbol: str, price: str, now: datetime) -> ValuationQuote:
    return ValuationQuote(
        symbol=symbol,
        price=Decimal(price),
        quality=QuoteQuality.CROSS_CHECKED,
        sources=("BINANCE", "COINGECKO"),
        source_timestamp=now,
        retrieved_at=now,
    )


def missing_quote(symbol: str, now: datetime) -> ValuationQuote:
    return ValuationQuote(
        symbol=symbol,
        price=None,
        quality=QuoteQuality.MISSING,
        sources=(),
        source_timestamp=None,
        retrieved_at=now,
        issue_codes=("reference_unavailable",),
    )


def test_default_agent_uses_official_read_only_market_data_endpoint(
    tmp_path: Path,
) -> None:
    agent = InvestmentAdvisorAgent(
        load_agent_config("config/agent.yaml"),
        state_dir=tmp_path,
    )

    assert agent.market_data.primary.base_url == "https://data-api.binance.vision"
    assert agent.market_data.primary.exchange == "BINANCE_DATA"
    assert agent.valuation_quotes.exchange is agent.market_data.primary


class MissingReferenceMarketData(FakeMarketData):
    async def cross_check_usd(self, coin_id: str) -> dict[str, dict[str, str]]:
        self.reference_calls.append(coin_id)
        if coin_id == "bitcoin":
            raise RuntimeError("reference unavailable")
        return {coin_id: {"usd": "3035"}}


class ConflictedReferenceMarketData(FakeMarketData):
    async def cross_check_usd(self, coin_id: str) -> dict[str, dict[str, str]]:
        self.reference_calls.append(coin_id)
        price = "90000" if coin_id == "bitcoin" else "3035"
        return {coin_id: {"usd": price}}


class PartialFailureMarketData(FakeMarketData):
    async def klines(
        self,
        symbol: str,
        interval: str,
        limit: int,
    ) -> list[KlineData]:
        if symbol == "BTC/USDT" and interval == "4h":
            self.calls.append((symbol, interval, limit))
            raise RuntimeError("BTC 4h unavailable")
        return await super().klines(symbol, interval, limit)


class InverseDailyMarketData(FakeMarketData):
    async def klines(
        self,
        symbol: str,
        interval: str,
        limit: int,
    ) -> list[KlineData]:
        if interval != "1d":
            return await super().klines(symbol, interval, limit)
        self.calls.append((symbol, interval, limit))
        price = Decimal("100") if symbol.startswith("BTC") else Decimal("200")
        returns = (
            Decimal("0.10"),
            Decimal("-0.05"),
            Decimal("0.20"),
            Decimal("-0.10"),
        )
        bars: list[KlineData] = []
        for index in range(limit):
            if index:
                change = returns[(index - 1) % len(returns)]
                if symbol.startswith("ETH"):
                    change = -change
                price *= Decimal("1") + change
            bars.append(
                KlineData(
                    timestamp=self.now - timedelta(days=limit - 1 - index),
                    symbol=symbol,
                    exchange="FIXTURE",
                    interval=interval,
                    open=price,
                    high=price + 1,
                    low=price - 1,
                    close=price,
                    volume=Decimal("100"),
                )
            )
        return bars


class CapturingRiskPolicy(RiskPolicy):
    def __init__(self, config: AgentConfig) -> None:
        super().__init__(config.portfolio, config.risk)
        self.contexts: list[RiskContext] = []

    def apply(
        self,
        advice: TradingAdvice,
        context: RiskContext,
    ) -> TradingAdvice:
        self.contexts.append(context)
        return advice


@pytest.mark.asyncio
async def test_daily_cycle_uses_real_bars_and_records_one_snapshot(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    config = load_agent_config("config/agent.yaml")
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    tracker.set_cash(Decimal("100000"))
    fake = FakeMarketData(now)
    agent = InvestmentAdvisorAgent(
        config,
        market_data=fake,
        portfolio_tracker=tracker,
    )

    brief = await agent.run_daily_cycle(now=now)

    assert len(fake.calls) == 6
    assert fake.reference_calls == ["bitcoin", "ethereum"]
    assert len(tracker.history) == 1
    assert {section.symbol for section in brief.symbol_sections} == {
        "BTC/USDT",
        "ETH/USDT",
    }
    assert all(section.data_quality == "good" for section in brief.symbol_sections)
    assert all(
        section.source_timestamp is not None for section in brief.symbol_sections
    )
    assert "2026-07-13 08:00 UTC+08:00" in agent.brief_generator.render_markdown(brief)
    assert "2026-07-13 08:00 UTC+08:00" in brief.title
    assert brief.next_check == now + timedelta(hours=4)


@pytest.mark.asyncio
async def test_daily_cycle_reports_real_nonzero_current_position(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    config = load_agent_config("config/agent.yaml")
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    tracker.set_cash(Decimal("100000"))
    tracker.add_position("BTC/USDT", Decimal("0.5"), Decimal("59000"))
    agent = InvestmentAdvisorAgent(
        config,
        market_data=FakeMarketData(now),
        valuation_quotes=FakeValuationQuoteService(
            {"BTC/USDT": good_quote("BTC/USDT", "60025", now)}
        ),
        portfolio_tracker=tracker,
    )

    brief = await agent.run_daily_cycle(now=now)

    prices = {
        "BTC/USDT": Decimal("60025"),
        "ETH/USDT": Decimal("3025"),
    }
    expected = tracker.position_pct("BTC/USDT", prices)
    btc = next(
        section for section in brief.symbol_sections if section.symbol == "BTC/USDT"
    )
    assert expected > 0
    assert btc.current_position == expected
    assert f"当前仓位: {expected:.1%}" in agent.brief_generator.render_markdown(brief)


@pytest.mark.asyncio
async def test_missing_cross_check_records_issue_without_conflicting_primary(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    config = load_agent_config("config/agent.yaml")
    agent = InvestmentAdvisorAgent(
        config,
        market_data=MissingReferenceMarketData(now),
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )

    batch = await agent._fetch_all_data(now)

    btc = batch["BTC/USDT"]["1h"]
    assert btc.latest_price == Decimal("60025")
    assert btc.status is QualityStatus.GOOD
    assert btc.issue_codes == ("cross_check_unavailable",)


@pytest.mark.asyncio
async def test_conflicted_cross_check_vetoes_increase(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    config = load_agent_config("config/agent.yaml")
    agent = InvestmentAdvisorAgent(
        config,
        market_data=ConflictedReferenceMarketData(now),
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )

    brief = await agent.run_daily_cycle(now=now)

    btc = next(
        section for section in brief.symbol_sections if section.symbol == "BTC/USDT"
    )
    assert btc.data_quality == QualityStatus.CONFLICTED.value
    assert btc.advice_action == AdviceAction.WATCH.value
    assert btc.target_position == Decimal("0")
    assert btc.price is None


@pytest.mark.asyncio
async def test_one_timeframe_failure_isolated_and_vetoes_symbol_increase(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    config = load_agent_config("config/agent.yaml")
    fake = PartialFailureMarketData(now)
    agent = InvestmentAdvisorAgent(
        config,
        market_data=fake,
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )

    brief = await agent.run_daily_cycle(now=now)

    sections = {section.symbol: section for section in brief.symbol_sections}
    assert len(fake.calls) == 6
    assert set(sections) == {"BTC/USDT", "ETH/USDT"}
    assert sections["BTC/USDT"].market_state == MarketState.INSUFFICIENT_DATA.value
    assert sections["BTC/USDT"].advice_action == AdviceAction.WATCH.value
    assert sections["BTC/USDT"].target_position == Decimal("0")
    assert sections["ETH/USDT"].market_state != MarketState.INSUFFICIENT_DATA.value
    assert sections["BTC/USDT"].data_quality == QualityStatus.INSUFFICIENT.value
    assert sections["BTC/USDT"].quality_by_interval["4h"] == "insufficient"
    assert sections["BTC/USDT"].source_timestamps["4h"] is None
    markdown = agent.brief_generator.render_markdown(brief)
    assert "4h:insufficient" in markdown
    assert "4h:N/A" in markdown


@pytest.mark.asyncio
async def test_quick_check_reuses_validated_batch_cross_check_and_risk_veto(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    config = load_agent_config("config/agent.yaml")
    fake = PartialFailureMarketData(now)
    agent = InvestmentAdvisorAgent(
        config,
        market_data=fake,
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )

    result = await agent.run_quick_check("BTC/USDT", now=now)

    assert fake.calls == [
        ("BTC/USDT", interval, config.data_quality.required_bars[interval])
        for interval in config.intervals
    ]
    assert fake.reference_calls == ["bitcoin"]
    assert result["data_quality"] == "insufficient"
    assert result["advice"] == AdviceAction.WATCH.value
    assert result["target_position"] == "0"
    assert result["quality_by_interval"]["4h"] == "insufficient"


class CompleteFailureMarketData(FakeMarketData):
    async def klines(self, symbol: str, interval: str, limit: int) -> list[KlineData]:
        self.calls.append((symbol, interval, limit))
        raise RuntimeError("offline")


@pytest.mark.asyncio
async def test_complete_data_outage_never_reports_low_risk(tmp_path: Path) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    agent = InvestmentAdvisorAgent(
        load_agent_config("config/agent.yaml"),
        market_data=CompleteFailureMarketData(now),
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )

    brief = await agent.run_daily_cycle(now=now)

    assert brief.risk_section.overall_risk_level in {"高风险", "极高风险"}
    assert "unavailable" in " ".join(brief.risk_section.active_warnings)
    assert all(section.price is None for section in brief.symbol_sections)


@pytest.mark.asyncio
async def test_held_position_data_outage_emits_auditable_degraded_report(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    tracker.set_cash(Decimal("1000"))
    tracker.add_position("BTC/USDT", Decimal("1"), Decimal("50000"))
    audit_path = tmp_path / "audit.jsonl"
    agent = InvestmentAdvisorAgent(
        load_agent_config("config/agent.yaml"),
        market_data=CompleteFailureMarketData(now),
        valuation_quotes=FakeValuationQuoteService(
            {"BTC/USDT": missing_quote("BTC/USDT", now)}
        ),
        portfolio_tracker=tracker,
        audit_writer=AuditWriter(audit_path),
    )

    brief = await agent.run_daily_cycle(now=now)

    assert tracker.history == []
    assert brief.portfolio_section.valuation_status == "unavailable"
    assert brief.portfolio_section.snapshot_recorded is False
    assert {item.symbol for item in brief.symbol_sections} == {
        "BTC/USDT",
        "ETH/USDT",
    }
    assert brief.risk_section.overall_risk_level == "高风险"
    sections = {item.symbol: item for item in brief.symbol_sections}
    assert sections["BTC/USDT"].advice_action == AdviceAction.HOLD.value
    assert sections["BTC/USDT"].current_position is None
    assert sections["BTC/USDT"].target_position is None
    assert sections["ETH/USDT"].current_position == Decimal("0")
    assert "建议现金比例：unavailable" in brief.action_summary
    rows = [json.loads(line) for line in audit_path.read_text().splitlines()]
    assert len(rows) == 1
    assert rows[0]["portfolio_valuation"]["status"] == "unavailable"
    btc_audit = next(item for item in rows[0]["symbols"] if item["symbol"] == "BTC/USDT")
    assert btc_audit["action"] == AdviceAction.HOLD.value
    assert btc_audit["current_position_pct"] is None
    assert btc_audit["target_position_pct"] is None


@pytest.mark.asyncio
async def test_quick_check_fetches_marks_for_other_nonzero_holdings(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    tracker.set_cash(Decimal("1000"))
    tracker.add_position("ETH/USDT", Decimal("1"), Decimal("3000"))
    fake = FakeMarketData(now)
    agent = InvestmentAdvisorAgent(
        load_agent_config("config/agent.yaml"),
        market_data=fake,
        valuation_quotes=FakeValuationQuoteService(
            {"ETH/USDT": good_quote("ETH/USDT", "3025", now)}
        ),
        portfolio_tracker=tracker,
    )

    result = await agent.run_quick_check("BTC/USDT", now=now)

    assert len(fake.calls) == 6
    assert {call[0] for call in fake.calls} == {"BTC/USDT", "ETH/USDT"}
    assert result["portfolio_valuation"] == "available"


def test_portfolio_targets_are_deterministically_clamped_to_total_cap(
    tmp_path: Path,
) -> None:
    base = load_agent_config("config/agent.yaml")
    config = replace(
        base,
        portfolio=PortfolioPolicyConfig(
            max_position_pct=Decimal("0.40"),
            max_total_crypto_pct=Decimal("0.50"),
        ),
    )
    agent = InvestmentAdvisorAgent(
        config,
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )
    candidates = {
        symbol: TradingAdvice(
            symbol=symbol,
            action=AdviceAction.INCREASE,
            confidence=Decimal("0.8"),
            target_position_pct=Decimal("0.40"),
            reason="trend",
            trigger="4h and 1d uptrend",
            invalidation_conditions=["4h reversal"],
            valid_for_hours=72,
            risk_level="moderate",
            expected_scenarios=["trend continues"],
        )
        for symbol in config.symbols
    }

    clamped = agent._clamp_portfolio_targets(
        candidates,
        {symbol: Decimal("0") for symbol in config.symbols},
        Decimal("0"),
    )
    targets = {symbol: item.target_position_pct for symbol, item in clamped.items()}

    assert sum(targets.values(), Decimal("0")) == Decimal("0.50")
    assert targets == {"BTC/USDT": Decimal("0.25"), "ETH/USDT": Decimal("0.25")}
    assert all(item.action is AdviceAction.INCREASE for item in clamped.values())


@pytest.mark.asyncio
async def test_daily_cycle_analyzes_only_btc_eth_but_values_every_holding(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 14, 8, 0, tzinfo=timezone.utc)
    config = load_agent_config("config/agent.yaml")
    tracker = PortfolioTracker(
        tmp_path / "portfolio.json",
        allowed_symbols=config.allowed_position_symbols,
    )
    tracker.set_cash(Decimal("9000"))
    tracker.add_position("BTC/USDT", Decimal("0.1"), Decimal("79000"))
    tracker.add_position("HYPE/USDT", Decimal("20"), Decimal("70"))
    market = FakeMarketData(now)
    quotes = FakeValuationQuoteService(
        {
            "BTC/USDT": good_quote("BTC/USDT", "70000", now),
            "HYPE/USDT": good_quote("HYPE/USDT", "63.6", now),
        }
    )
    agent = InvestmentAdvisorAgent(
        config,
        market_data=market,
        valuation_quotes=quotes,
        portfolio_tracker=tracker,
    )

    brief = await agent.run_daily_cycle(now=now)

    assert len(market.calls) == 6
    assert {section.symbol for section in brief.symbol_sections} == {
        "BTC/USDT",
        "ETH/USDT",
    }
    assert quotes.calls == [(("BTC/USDT", "HYPE/USDT"), now)]
    assert brief.portfolio_section.total_nav == Decimal("17272.0")
    assert {item.symbol for item in brief.portfolio_section.positions} == {
        "BTC/USDT",
        "HYPE/USDT",
    }
    markdown = agent.brief_generator.render_markdown(brief)
    assert "山寨币仅计入组合风险，不生成加仓建议。" in markdown
    assert "HYPE/USDT" in markdown


@pytest.mark.asyncio
async def test_missing_alt_quote_skips_snapshot_and_vetoes_btc_increase(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 14, 8, 0, tzinfo=timezone.utc)
    config = load_agent_config("config/agent.yaml")
    tracker = PortfolioTracker(
        tmp_path / "portfolio.json",
        allowed_symbols=config.allowed_position_symbols,
    )
    tracker.set_cash(Decimal("9000"))
    tracker.add_position("BTC/USDT", Decimal("0.1"), Decimal("79000"))
    tracker.add_position("HYPE/USDT", Decimal("20"), Decimal("70"))
    quotes = FakeValuationQuoteService(
        {
            "BTC/USDT": good_quote("BTC/USDT", "70000", now),
            "HYPE/USDT": missing_quote("HYPE/USDT", now),
        }
    )
    agent = InvestmentAdvisorAgent(
        config,
        market_data=FakeMarketData(now),
        valuation_quotes=quotes,
        portfolio_tracker=tracker,
    )

    brief = await agent.run_daily_cycle(now=now)

    btc = next(item for item in brief.symbol_sections if item.symbol == "BTC/USDT")
    assert brief.portfolio_section.valuation_status == "unavailable"
    assert brief.portfolio_section.snapshot_recorded is False
    assert tracker.history == []
    assert btc.advice_action in {AdviceAction.WATCH.value, AdviceAction.HOLD.value}
    assert btc.target_position == btc.current_position


def test_full_portfolio_cap_reserves_valuation_only_exposure(tmp_path: Path) -> None:
    config = load_agent_config("config/agent.yaml")
    agent = InvestmentAdvisorAgent(
        config,
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )
    candidate = TradingAdvice(
        symbol="BTC/USDT",
        action=AdviceAction.INCREASE,
        confidence=Decimal("0.8"),
        target_position_pct=Decimal("0.34"),
        reason="trend",
        trigger="trend",
        invalidation_conditions=(),
        valid_for_hours=72,
        risk_level="moderate",
        expected_scenarios=(),
    )

    clamped = agent._clamp_portfolio_targets(
        {"BTC/USDT": candidate},
        {"BTC/USDT": Decimal("0.34")},
        Decimal("0.30"),
    )

    assert clamped["BTC/USDT"].target_position_pct == Decimal("0.30")
    assert clamped["BTC/USDT"].action is AdviceAction.REDUCE


def test_two_strategy_targets_share_remaining_full_portfolio_budget(
    tmp_path: Path,
) -> None:
    config = load_agent_config("config/agent.yaml")
    agent = InvestmentAdvisorAgent(
        config,
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )
    candidates = {
        symbol: TradingAdvice(
            symbol=symbol,
            action=AdviceAction.INCREASE,
            confidence=Decimal("0.8"),
            target_position_pct=Decimal("0.35"),
            reason="trend",
            trigger="trend",
            invalidation_conditions=(),
            valid_for_hours=72,
            risk_level="moderate",
            expected_scenarios=(),
        )
        for symbol in config.strategy_symbols
    }

    clamped = agent._clamp_portfolio_targets(
        candidates,
        {symbol: Decimal("0") for symbol in config.strategy_symbols},
        Decimal("0.20"),
    )

    assert sum(
        (item.target_position_pct for item in clamped.values()), Decimal("0")
    ) == Decimal("0.40")
    assert agent._cash_ratio_suggestion(clamped, Decimal("0.20")) == Decimal("0.40")


@pytest.mark.asyncio
async def test_loss_cooldown_is_visible_in_daily_risk_section(tmp_path: Path) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    agent = InvestmentAdvisorAgent(
        load_agent_config("config/agent.yaml"),
        market_data=FakeMarketData(now),
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )
    for _ in range(3):
        agent.record_trade_result("BTC/USDT", Decimal("-1"))

    brief = await agent.run_daily_cycle(now=now)

    assert brief.risk_section.cooldown_status == "已激活"
    assert any("冷静期" in warning for warning in brief.risk_section.active_warnings)


@pytest.mark.asyncio
async def test_loss_cooldown_expires_after_configured_1h_bars(tmp_path: Path) -> None:
    now = datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc)
    base = load_agent_config("config/agent.yaml")
    config = replace(
        base,
        signal_fusion=replace(base.signal_fusion, cooldown_after_loss_bars=1),
    )
    agent = InvestmentAdvisorAgent(
        config,
        market_data=FakeMarketData(now),
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )
    for _ in range(3):
        agent.record_trade_result(
            "BTC/USDT",
            Decimal("-1"),
            timestamp=now - timedelta(hours=2),
        )

    brief = await agent.run_daily_cycle(now=now)

    assert brief.risk_section.cooldown_status == "未激活"


@pytest.mark.asyncio
async def test_daily_cycle_preserves_inverse_correlation_sign(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 13, 0, 0, tzinfo=timezone.utc)
    config = load_agent_config("config/agent.yaml")
    agent = InvestmentAdvisorAgent(
        config,
        market_data=InverseDailyMarketData(now),
        portfolio_tracker=PortfolioTracker(tmp_path / "portfolio.json"),
    )
    risk_policy = CapturingRiskPolicy(config)
    agent.risk_policy = risk_policy

    await agent.run_daily_cycle(now=now)

    assert all(
        context.max_pair_correlation is not None
        and context.max_pair_correlation < Decimal("-0.9")
        for context in risk_policy.contexts
    )


def _trend_bars(
    interval: str,
    start: str,
    step: str,
    count: int,
    wick: str = "0.1",
) -> list[KlineData]:
    start_price = Decimal(start)
    price_step = Decimal(step)
    wick_size = Decimal(wick)
    interval_step = {
        "1h": timedelta(hours=1),
        "4h": timedelta(hours=4),
        "1d": timedelta(days=1),
    }[interval]
    return [
        KlineData(
            timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc)
            + interval_step * index,
            symbol="BTC/USDT",
            exchange="FIXTURE",
            interval=interval,
            open=start_price + price_step * index,
            high=start_price + price_step * index + wick_size,
            low=start_price + price_step * index - wick_size,
            close=start_price + price_step * index,
            volume=Decimal("100"),
        )
        for index in range(count)
    ]


def test_higher_timeframes_dominate_conflicting_1h_signal() -> None:
    state = MarketStateEngine().analyze(
        "BTC/USDT",
        _trend_bars("1h", "110", "-0.5", 25),
        _trend_bars("4h", "88", "0.7", 20),
        _trend_bars("1d", "82", "0.7", 35),
    )

    assert state.state is MarketState.UPTREND


@pytest.mark.parametrize(
    ("higher_step", "expected"),
    [
        ("0.01", MarketState.UPTREND),
        ("-0.01", MarketState.DOWNTREND),
    ],
)
def test_higher_timeframe_alignment_wins_over_narrow_1h_consolidation(
    higher_step: str,
    expected: MarketState,
) -> None:
    state = MarketStateEngine().analyze(
        "BTC/USDT",
        _trend_bars("1h", "100", "0", 25),
        _trend_bars("4h", "100", higher_step, 20),
        _trend_bars("1d", "100", higher_step, 35),
    )

    assert state.state is expected


def test_extreme_1h_volatility_overrides_aligned_higher_timeframe_direction() -> None:
    state = MarketStateEngine().analyze(
        "BTC/USDT",
        _trend_bars("1h", "100", "0", 25, wick="10"),
        _trend_bars("4h", "100", "0.1", 20),
        _trend_bars("1d", "100", "0.1", 35),
    )

    assert state.state is MarketState.HIGH_VOLATILITY

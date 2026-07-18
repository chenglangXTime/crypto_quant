"""Test the advisor agent core logic with synthetic data."""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from decimal import Decimal
import sys

from crypto_quant.advisor.market_state import MarketStateEngine, MarketState
from crypto_quant.advisor.signal_fusion import SignalFusionEngine, AdviceAction
from crypto_quant.advisor.daily_brief import DailyBriefGenerator, PortfolioBrief
from crypto_quant.advisor.portfolio_tracker import PortfolioTracker
from crypto_quant.data.models import KlineData


def create_synthetic_bars(
    start_price: Decimal,
    num_bars: int,
    trend: str = "up",
    volatility: Decimal = Decimal("0.01"),
) -> list[KlineData]:
    """Create synthetic OHLCV bars for testing."""
    bars = []
    price = start_price
    base_time = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)

    for i in range(num_bars):
        if trend == "up":
            change = Decimal(str(i * 0.0005)) + volatility
        elif trend == "down":
            change = -Decimal(str(i * 0.0005)) - volatility
        else:  # sideways
            change = Decimal("0")

        open_p = price
        close_p = price + change * price
        high_p = max(open_p, close_p) * (Decimal("1") + volatility * Decimal("0.5"))
        low_p = min(open_p, close_p) * (Decimal("1") - volatility * Decimal("0.5"))

        bar = KlineData(
            timestamp=base_time + timedelta(hours=i),
            symbol="BTC/USDT",
            exchange="TEST",
            interval="1h",
            open=open_p,
            high=high_p,
            low=low_p,
            close=close_p,
            volume=Decimal("1000"),
        )
        bars.append(bar)
        price = close_p

    return bars


def test_market_state():
    """Test market state identification."""
    print("=" * 60)
    print("TEST 1: Market State Identification")
    print("=" * 60)

    engine = MarketStateEngine()

    # Test uptrend
    bars_1h = create_synthetic_bars(Decimal("60000"), 25, "up", Decimal("0.005"))
    bars_4h = create_synthetic_bars(Decimal("60000"), 20, "up", Decimal("0.008"))
    bars_1d = create_synthetic_bars(Decimal("60000"), 10, "up", Decimal("0.01"))

    state = engine.analyze("BTC/USDT", bars_1h, bars_4h, bars_1d)
    print(f"Uptrend test: {state.state.value} (confidence: {state.confidence:.0%})")
    print(f"  Volatility: {state.volatility.value} ({state.volatility_pct:.2%})")
    print(f"  Trend: {state.trend_direction}")
    print(f"  Support: {state.support_level:.2f}, Resistance: {state.resistance_level:.2f}")

    assert state.state == MarketState.UPTREND, f"Expected UPTREND, got {state.state}"

    # Test downtrend with low volatility to avoid triggering high volatility
    bars_1h = create_synthetic_bars(Decimal("60000"), 25, "down", Decimal("0.001"))
    bars_4h = create_synthetic_bars(Decimal("60000"), 20, "down", Decimal("0.001"))
    bars_1d = create_synthetic_bars(Decimal("60000"), 10, "down", Decimal("0.001"))

    state = engine.analyze("BTC/USDT", bars_1h, bars_4h, bars_1d)
    print(f"Downtrend test: {state.state.value} (confidence: {state.confidence:.0%})")

    assert state.state == MarketState.DOWNTREND, f"Expected DOWNTREND, got {state.state}"

    # Test high volatility
    bars_1h = create_synthetic_bars(Decimal("60000"), 25, "sideways", Decimal("0.08"))
    bars_4h = create_synthetic_bars(Decimal("60000"), 20, "sideways", Decimal("0.08"))
    bars_1d = create_synthetic_bars(Decimal("60000"), 10, "sideways", Decimal("0.08"))

    state = engine.analyze("BTC/USDT", bars_1h, bars_4h, bars_1d)
    print(f"High vol test: {state.state.value} (confidence: {state.confidence:.0%})")

    assert state.state == MarketState.HIGH_VOLATILITY, (
        f"Expected HIGH_VOLATILITY, got {state.state}"
    )

    print("✅ Market state tests passed!\n")


def test_signal_fusion():
    """Test signal fusion and advice generation."""
    print("=" * 60)
    print("TEST 2: Signal Fusion")
    print("=" * 60)

    engine = SignalFusionEngine()

    # Create uptrend state with low volatility
    market_state = MarketStateEngine().analyze(
        "BTC/USDT",
        create_synthetic_bars(Decimal("60000"), 25, "up", Decimal("0.001")),
        create_synthetic_bars(Decimal("60000"), 20, "up", Decimal("0.001")),
        create_synthetic_bars(Decimal("60000"), 10, "up", Decimal("0.001")),
    )

    # Test with no position
    advice = engine.generate_advice("BTC/USDT", market_state, Decimal("0"), [], [], [], None)
    print(f"No position, uptrend: {advice.action.value}")
    print(f"  Target: {advice.target_position_pct:.1%}")
    print(f"  Reason: {advice.reason}")
    print(f"  Valid: {advice.valid_for_hours}h")

    assert advice.action in (AdviceAction.INCREASE, AdviceAction.MINOR_ADD), (
        f"Expected INCREASE/MINOR_ADD, got {advice.action}"
    )

    # Test with existing position
    advice = engine.generate_advice("BTC/USDT", market_state, Decimal("0.20"), [], [], [], None)
    print(f"20% position, uptrend: {advice.action.value}")
    print(f"  Target: {advice.target_position_pct:.1%}")

    # Test with max position
    advice = engine.generate_advice("BTC/USDT", market_state, Decimal("0.24"), [], [], [], None)
    print(f"24% position, uptrend: {advice.action.value}")

    assert advice.action == AdviceAction.HOLD, f"Expected HOLD at max position, got {advice.action}"

    # Test downtrend with low volatility
    market_state = MarketStateEngine().analyze(
        "BTC/USDT",
        create_synthetic_bars(Decimal("60000"), 25, "down", Decimal("0.001")),
        create_synthetic_bars(Decimal("60000"), 20, "down", Decimal("0.001")),
        create_synthetic_bars(Decimal("60000"), 10, "down", Decimal("0.001")),
    )

    advice = engine.generate_advice("BTC/USDT", market_state, Decimal("0.15"), [], [], [], None)
    print(f"15% position, downtrend: {advice.action.value}")
    print(f"  Target: {advice.target_position_pct:.1%}")

    assert advice.action == AdviceAction.REDUCE, (
        f"Expected REDUCE in downtrend, got {advice.action}"
    )

    print("✅ Signal fusion tests passed!\n")


def test_portfolio_tracker():
    """Test portfolio tracking."""
    print("=" * 60)
    print("TEST 3: Portfolio Tracker")
    print("=" * 60)

    tracker = PortfolioTracker()
    tracker.set_cash(Decimal("100000"))

    tracker.add_position("BTC/USDT", Decimal("0.5"), Decimal("60000"))
    tracker.add_position("ETH/USDT", Decimal("5"), Decimal("3000"))

    prices = {
        "BTC/USDT": Decimal("65000"),
        "ETH/USDT": Decimal("3200"),
    }

    nav = tracker.nav(prices)
    crypto_value = tracker.total_crypto_value(prices)
    unrealized = tracker.total_unrealized_pnl(prices)

    print(f"NAV: {nav:.2f} USDT")
    print(f"Crypto value: {crypto_value:.2f} USDT")
    print(f"Unrealized PnL: {unrealized:.2f} USDT")
    print(f"Crypto ratio: {tracker.crypto_ratio(prices):.1%}")

    assert nav > 0, "NAV should be positive"
    assert unrealized > 0, "Should have unrealized gains in this scenario"

    print("✅ Portfolio tracker tests passed!\n")


def test_daily_brief():
    """Test daily brief generation."""
    print("=" * 60)
    print("TEST 4: Daily Brief Generation")
    print("=" * 60)

    generator = DailyBriefGenerator()

    # Create portfolio brief
    portfolio = PortfolioBrief(
        total_nav=Decimal("150000"),
        cash_ratio=Decimal("0.5"),
        crypto_ratio=Decimal("0.5"),
        total_unrealized_pnl=Decimal("5000"),
        total_realized_pnl=Decimal("2000"),
        max_drawdown_pct=Decimal("0.03"),
        daily_drawdown_pct=Decimal("0.005"),
        days_since_high=2,
        position_count=2,
    )

    # Create market states (simplified)
    from crypto_quant.advisor.market_state import MultiSymbolState

    states = MultiSymbolState(
        states={},
        overall_sentiment="mixed",
        risk_level="moderate",
        correlation_warning=False,
        timestamp=datetime.now(timezone.utc),
    )

    # Create advice (simplified)
    from crypto_quant.advisor.signal_fusion import PortfolioAdvice

    advice = PortfolioAdvice(
        timestamp=datetime.now(timezone.utc),
        symbol_advices={},
        overall_action="观望型",
        cash_ratio_suggestion=Decimal("0.5"),
        risk_summary="中等风险",
        macro_warnings=[],
        next_check_time=datetime.now(timezone.utc) + timedelta(hours=24),
    )

    brief = generator.generate(
        advice,
        states,
        portfolio,
        {},
        {},
        analysis_run_id="test-daily-brief",
        rule_version="advisor-v1",
    )

    # Render markdown
    md = generator.render_markdown(brief)
    print("Generated brief preview:")
    print("-" * 60)
    print(md[:500] + "...")
    print("-" * 60)

    assert "每日简报" in md
    assert "📊 市场概览" in md
    assert "💼 持仓概况" in md
    assert "⚠️ 风险评估" in md

    print("✅ Daily brief tests passed!\n")


def test_end_to_end():
    """End-to-end test with the advisor agent."""
    print("=" * 60)
    print("TEST 5: End-to-End Agent Test")
    print("=" * 60)

    from crypto_quant.advisor.config import load_agent_config

    config = load_agent_config("config/agent.yaml")

    # We can't run the full agent without network, but we can instantiate it
    print("Agent config:")
    print(f"  Symbols: {config.symbols}")
    print(f"  Max position: {config.max_position_pct:.0%}")
    print(f"  Max crypto: {config.max_total_crypto_pct:.0%}")
    print(f"  Report interval: {config.report_interval_hours}h")

    print("✅ End-to-end config tests passed!\n")


if __name__ == "__main__":
    print("\n")
    print("╔" + "=" * 58 + "╗")
    print("║" + " " * 12 + "Investment Advisor Agent Tests" + " " * 16 + "║")
    print("╚" + "=" * 58 + "╝")
    print()

    try:
        test_market_state()
        test_signal_fusion()
        test_portfolio_tracker()
        test_daily_brief()
        test_end_to_end()

        print("=" * 60)
        print("🎉 ALL TESTS PASSED!")
        print("=" * 60)
        print()
        print("Agent is ready to use. Run with:")
        print("  python main_agent.py brief")
        print("  python main_agent.py check BTC/USDT")
        print("  python main_agent.py position add BTC/USDT 0.5 60000")
        print("  python main_agent.py cash 100000")

    except Exception as e:
        print(f"❌ TEST FAILED: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)

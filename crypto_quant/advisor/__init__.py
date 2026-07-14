"""Advisor package initialization."""

from __future__ import annotations

from crypto_quant.advisor.agent import InvestmentAdvisorAgent
from crypto_quant.advisor.config import AgentConfig
from crypto_quant.advisor.market_state import MarketState, MarketStateEngine, MarketStateResult
from crypto_quant.advisor.signal_fusion import AdviceAction, SignalFusionEngine, TradingAdvice, PortfolioAdvice
from crypto_quant.advisor.daily_brief import DailyBrief, DailyBriefGenerator
from crypto_quant.advisor.portfolio_tracker import PortfolioTracker, ManualPosition

__all__ = [
    "AgentConfig",
    "InvestmentAdvisorAgent",
    "MarketState",
    "MarketStateEngine",
    "MarketStateResult",
    "AdviceAction",
    "SignalFusionEngine",
    "TradingAdvice",
    "PortfolioAdvice",
    "DailyBrief",
    "DailyBriefGenerator",
    "PortfolioTracker",
    "ManualPosition",
]

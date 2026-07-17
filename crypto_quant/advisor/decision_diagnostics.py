"""Structured evidence from one pure advisor decision."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping

from crypto_quant.advisor.signal_fusion import AdviceAction, PortfolioAdvice


@dataclass(frozen=True, slots=True)
class SymbolDecisionDiagnostics:
    """One symbol's candidate, guard, and approved decision facts."""

    symbol: str
    market_state: str
    action: AdviceAction
    allocation_before: Decimal
    candidate_target: Decimal
    risk_target: Decimal
    approved_target: Decimal
    data_veto: bool
    valuation_veto: bool
    risk_breaker: bool
    correlation_veto: bool
    portfolio_cap_applied: bool
    reason: str


@dataclass(frozen=True, slots=True)
class AdvisorDecisionResult:
    """Advice plus structured diagnostics produced by the same code path."""

    advice: PortfolioAdvice
    symbols: Mapping[str, SymbolDecisionDiagnostics]

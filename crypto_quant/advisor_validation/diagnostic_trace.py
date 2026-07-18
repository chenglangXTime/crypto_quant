"""Optional structured traces from frozen advisor replay decisions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class DecisionTrace:
    """One symbol's structured facts at one causal decision timestamp."""

    replay_label: str
    scenario: str
    advice_run_id: str
    decision_time: datetime
    symbol: str
    market_state: str
    action: str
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


class ReplayTraceCollector:
    """Collect traces without participating in replay decisions or identity."""

    def __init__(self) -> None:
        self._records: list[DecisionTrace] = []

    @property
    def records(self) -> tuple[DecisionTrace, ...]:
        return tuple(self._records)

    def record(self, trace: DecisionTrace) -> None:
        self._records.append(trace)

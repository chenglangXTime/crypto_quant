"""Fixed benchmark allocation schedules sharing the research fill engine."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Sequence
from zoneinfo import ZoneInfo

from crypto_quant.advisor_validation.simulation import AllocationDecision


_SHANGHAI = ZoneInfo("Asia/Shanghai")


def buy_and_hold_decision(name: str, decision_time: datetime) -> AllocationDecision:
    """Create one raw market-reference allocation at the first eligible decision."""
    targets = {
        "btc_hold": {"BTC/USDT": Decimal("1"), "ETH/USDT": Decimal("0")},
        "eth_hold": {"BTC/USDT": Decimal("0"), "ETH/USDT": Decimal("1")},
        "balanced_hold": {
            "BTC/USDT": Decimal("0.5"),
            "ETH/USDT": Decimal("0.5"),
        },
    }
    if name not in targets:
        raise ValueError(f"unsupported benchmark: {name}")
    return AllocationDecision(
        advice_run_id=f"benchmark-{name}",
        decision_time=decision_time,
        targets=targets[name],
        reason_codes={symbol: name for symbol in targets[name]},
        enforce_advisor_limits=False,
    )


def dca_decisions(
    eligible_decisions: Sequence[datetime],
    *,
    tranche_count: int,
) -> tuple[AllocationDecision, ...]:
    """Deploy a fixed 60% risk budget over first eligible calendar months."""
    if tranche_count <= 0:
        raise ValueError("tranche_count must be positive")
    first_by_month: dict[tuple[int, int], datetime] = {}
    for decision_time in sorted(eligible_decisions):
        local = decision_time.astimezone(_SHANGHAI)
        first_by_month.setdefault((local.year, local.month), decision_time)
    selected = tuple(first_by_month.values())[:tranche_count]
    per_asset_step = Decimal("0.30") / Decimal(tranche_count)
    decisions: list[AllocationDecision] = []
    for index, decision_time in enumerate(selected, start=1):
        target = per_asset_step * Decimal(index)
        targets = {"BTC/USDT": target, "ETH/USDT": target}
        decisions.append(
            AllocationDecision(
                advice_run_id=f"benchmark-dca-{tranche_count}-{index}",
                decision_time=decision_time,
                targets=targets,
                reason_codes={symbol: "dca_tranche" for symbol in targets},
            )
        )
    return tuple(decisions)


def risk_matched_quarterly_decisions(
    eligible_decisions: Sequence[datetime],
) -> tuple[AllocationDecision, ...]:
    """Create the first 30/30/40 rebalance decision of each calendar quarter."""
    first_by_quarter: dict[tuple[int, int], datetime] = {}
    for decision_time in sorted(eligible_decisions):
        local = decision_time.astimezone(_SHANGHAI)
        quarter = (local.month - 1) // 3 + 1
        first_by_quarter.setdefault((local.year, quarter), decision_time)
    targets = {"BTC/USDT": Decimal("0.30"), "ETH/USDT": Decimal("0.30")}
    return tuple(
        AllocationDecision(
            advice_run_id=f"benchmark-risk-matched-{year}-Q{quarter}",
            decision_time=decision_time,
            targets=targets,
            reason_codes={symbol: "quarterly_rebalance" for symbol in targets},
        )
        for (year, quarter), decision_time in first_by_quarter.items()
    )


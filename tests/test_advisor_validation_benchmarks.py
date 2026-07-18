from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from crypto_quant.advisor_validation.benchmarks import (
    buy_and_hold_decision,
    dca_decisions,
    risk_matched_quarterly_decisions,
)


UTC = timezone.utc


def _monthly_decisions(count: int) -> tuple[datetime, ...]:
    return tuple(
        datetime(2025 + (month - 1) // 12, (month - 1) % 12 + 1, 4, tzinfo=UTC)
        for month in range(1, count + 1)
    )


def test_raw_market_references_use_shared_allocation_decisions() -> None:
    when = datetime(2025, 1, 1, 4, tzinfo=UTC)

    btc = buy_and_hold_decision("btc_hold", when)
    eth = buy_and_hold_decision("eth_hold", when)
    balanced = buy_and_hold_decision("balanced_hold", when)

    assert btc.targets == {"BTC/USDT": Decimal("1"), "ETH/USDT": Decimal("0")}
    assert eth.targets == {"BTC/USDT": Decimal("0"), "ETH/USDT": Decimal("1")}
    assert balanced.targets == {
        "BTC/USDT": Decimal("0.5"),
        "ETH/USDT": Decimal("0.5"),
    }
    assert not btc.enforce_advisor_limits
    assert not eth.enforce_advisor_limits
    assert not balanced.enforce_advisor_limits


def test_dca_uses_twelve_or_six_monthly_tranches_without_external_cash() -> None:
    continuous = dca_decisions(_monthly_decisions(14), tranche_count=12)
    window = dca_decisions(_monthly_decisions(6), tranche_count=6)

    assert len(continuous) == 12
    assert continuous[0].targets == {
        "BTC/USDT": Decimal("0.025"),
        "ETH/USDT": Decimal("0.025"),
    }
    assert continuous[-1].targets == {
        "BTC/USDT": Decimal("0.300"),
        "ETH/USDT": Decimal("0.300"),
    }
    assert len(window) == 6
    assert window[-1].targets == {
        "BTC/USDT": Decimal("0.30"),
        "ETH/USDT": Decimal("0.30"),
    }
    assert all(decision.enforce_advisor_limits for decision in window)


def test_risk_matched_rebalances_at_first_decision_of_each_quarter() -> None:
    decisions = (
        datetime(2025, 1, 1, 4, tzinfo=UTC),
        datetime(2025, 1, 2, 4, tzinfo=UTC),
        datetime(2025, 4, 1, 4, tzinfo=UTC),
        datetime(2025, 4, 2, 4, tzinfo=UTC),
    )

    quarterly = risk_matched_quarterly_decisions(decisions)

    assert [item.decision_time for item in quarterly] == [decisions[0], decisions[2]]
    assert all(
        item.targets
        == {"BTC/USDT": Decimal("0.30"), "ETH/USDT": Decimal("0.30")}
        for item in quarterly
    )


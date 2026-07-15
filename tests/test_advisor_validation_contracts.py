from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from crypto_quant.advisor.config import load_agent_config
from crypto_quant.advisor_validation.contracts import (
    BASE_COST,
    DECISION_HOURS_SHANGHAI,
    EXTREME_COST,
    MAX_POSITION_PCT,
    MAX_TOTAL_CRYPTO_PCT,
    RULE_VERSION,
    STARTING_NAV,
    STRATEGY_SYMBOLS,
    STRESS_COST,
    CostScenario,
    ValidationVerdict,
    assert_frozen_config,
    normalized_config_hash,
)
from crypto_quant.advisor_validation.errors import (
    DataFailureCode,
    ValidationError,
)


def test_frozen_validation_contract() -> None:
    assert RULE_VERSION == "advisor-v1.1"
    assert STRATEGY_SYMBOLS == ("BTC/USDT", "ETH/USDT")
    assert DECISION_HOURS_SHANGHAI == (0, 4, 8, 12, 16, 20)
    assert STARTING_NAV == Decimal("100000")
    assert MAX_POSITION_PCT == Decimal("0.35")
    assert MAX_TOTAL_CRYPTO_PCT == Decimal("0.60")
    assert BASE_COST == CostScenario("base", Decimal("0.0010"), Decimal("0.0005"))
    assert STRESS_COST == CostScenario(
        "stress", Decimal("0.0020"), Decimal("0.0010")
    )
    assert EXTREME_COST == CostScenario(
        "extreme", Decimal("0.0050"), Decimal("0.0025")
    )
    assert {item.value for item in ValidationVerdict} == {
        "PASS",
        "FAIL",
        "INVALID_DATA",
    }


def test_validation_refuses_rule_or_parameter_drift() -> None:
    config = load_agent_config("config/agent.yaml")
    changed_rule = replace(config, rule_version="advisor-v1.2")
    changed_risk = replace(
        config,
        risk=replace(config.risk, max_total_drawdown_pct=Decimal("0.11")),
    )

    for changed in (changed_rule, changed_risk):
        with pytest.raises(ValidationError) as caught:
            assert_frozen_config(changed)
        assert caught.value.code is DataFailureCode.CONFIG_MISMATCH
        assert str(caught.value) == "VALIDATION_CONFIG_MISMATCH"


def test_config_hash_is_deterministic_and_excludes_notifications() -> None:
    config = load_agent_config("config/agent.yaml")
    notifications_disabled = replace(
        config,
        notification=replace(config.notification, enabled=False, channel="disabled"),
    )

    assert_frozen_config(config)
    first = normalized_config_hash(config)
    second = normalized_config_hash(notifications_disabled)

    assert first == second
    assert len(first) == 64
    assert all(character in "0123456789abcdef" for character in first)


def test_validation_error_serializes_only_stable_safe_context() -> None:
    error = ValidationError(
        DataFailureCode.DOWNLOAD_FAILED,
        {"symbol": "BTC/USDT", "page": 3},
    )

    assert error.to_public_dict() == {
        "error_code": "DATA_DOWNLOAD_FAILED",
        "context": {"page": 3, "symbol": "BTC/USDT"},
    }
    assert "http" not in str(error).lower()
    assert "token" not in str(error).lower()


@pytest.mark.parametrize(
    "context",
    [
        {"url": "https://example.invalid"},
        {"detail": "token=private"},
        {"exception": RuntimeError("private")},
    ],
)
def test_validation_error_rejects_unsafe_context(context: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="unsafe validation error context"):
        ValidationError(DataFailureCode.DOWNLOAD_FAILED, context)


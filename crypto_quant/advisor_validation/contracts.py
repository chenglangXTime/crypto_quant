"""Frozen public contracts for advisor-v1.1 historical validation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any

from crypto_quant.advisor.config import AgentConfig
from crypto_quant.advisor_validation.errors import (
    DataFailureCode,
    ValidationError,
)


RULE_VERSION = "advisor-v1.1"
STRATEGY_SYMBOLS = ("BTC/USDT", "ETH/USDT")
DECISION_HOURS_SHANGHAI = (0, 4, 8, 12, 16, 20)
STARTING_NAV = Decimal("100000")
MAX_POSITION_PCT = Decimal("0.35")
MAX_TOTAL_CRYPTO_PCT = Decimal("0.60")
ANNUALIZATION_DAYS = 365
MAX_DRAWDOWN_GATE = Decimal("0.10")
POSITIVE_WINDOW_GATE = Decimal("0.60")
MIN_ELIGIBLE_WINDOWS = 8


class ValidationVerdict(str, Enum):
    """Overall historical validation outcome."""

    PASS = "PASS"
    FAIL = "FAIL"
    INVALID_DATA = "INVALID_DATA"


@dataclass(frozen=True, slots=True)
class CostScenario:
    """One-way research execution cost assumptions."""

    name: str
    fee_rate: Decimal
    slippage_rate: Decimal


@dataclass(frozen=True, slots=True)
class GateResult:
    """One mandatory verdict-gate outcome with normalized evidence."""

    name: str
    passed: bool
    actual: str | None
    threshold: str
    evidence: tuple[str, ...]


BASE_COST = CostScenario("base", Decimal("0.0010"), Decimal("0.0005"))
STRESS_COST = CostScenario("stress", Decimal("0.0020"), Decimal("0.0010"))
EXTREME_COST = CostScenario("extreme", Decimal("0.0050"), Decimal("0.0025"))
COST_SCENARIOS = (BASE_COST, STRESS_COST, EXTREME_COST)


_FROZEN_AGENT_CONFIG: dict[str, Any] = {
    "rule_version": RULE_VERSION,
    "strategy_symbols": list(STRATEGY_SYMBOLS),
    "intervals": ["1h", "4h", "1d"],
    "report_interval_hours": 24,
    "timezone_offset": 8,
    "portfolio": {
        "max_position_pct": "0.35",
        "max_total_crypto_pct": "0.60",
    },
    "market_state": {
        "donchian_window_1h": 20,
        "donchian_window_4h": 18,
        "donchian_window_1d": 7,
        "volatility_period": 14,
        "consolidation_threshold": "0.03",
        "high_volatility_threshold": "0.05",
    },
    "signal_fusion": {
        "volatility_reduce_threshold": "0.04",
        "consolidation_reduce_threshold": "0.03",
        "trend_follow_min_confidence": "0.70",
        "cooldown_after_loss_bars": 72,
    },
    "risk": {
        "max_daily_drawdown_pct": "0.05",
        "max_total_drawdown_pct": "0.10",
        "max_return_correlation": "0.85",
    },
    "data_quality": {
        "required_bars": {"1h": 25, "4h": 20, "1d": 35},
        "max_age_minutes": {"1h": 120, "4h": 480, "1d": 2880},
        "max_cross_source_deviation_pct": "0.02",
    },
    "schedule": {
        "timezone": "Asia/Shanghai",
        "daily_brief_time": "08:00",
        "event_check_interval_hours": 4,
    },
}


def _decimal_text(value: Decimal) -> str:
    return format(value, "f")


def _normalized_agent_config(config: AgentConfig) -> dict[str, Any]:
    return {
        "rule_version": config.rule_version,
        "strategy_symbols": list(config.strategy_symbols),
        "intervals": list(config.intervals),
        "report_interval_hours": config.report_interval_hours,
        "timezone_offset": config.timezone_offset,
        "portfolio": {
            "max_position_pct": _decimal_text(config.portfolio.max_position_pct),
            "max_total_crypto_pct": _decimal_text(
                config.portfolio.max_total_crypto_pct
            ),
        },
        "market_state": {
            "donchian_window_1h": config.market_state.donchian_window_1h,
            "donchian_window_4h": config.market_state.donchian_window_4h,
            "donchian_window_1d": config.market_state.donchian_window_1d,
            "volatility_period": config.market_state.volatility_period,
            "consolidation_threshold": _decimal_text(
                config.market_state.consolidation_threshold
            ),
            "high_volatility_threshold": _decimal_text(
                config.market_state.high_volatility_threshold
            ),
        },
        "signal_fusion": {
            "volatility_reduce_threshold": _decimal_text(
                config.signal_fusion.volatility_reduce_threshold
            ),
            "consolidation_reduce_threshold": _decimal_text(
                config.signal_fusion.consolidation_reduce_threshold
            ),
            "trend_follow_min_confidence": _decimal_text(
                config.signal_fusion.trend_follow_min_confidence
            ),
            "cooldown_after_loss_bars": config.signal_fusion.cooldown_after_loss_bars,
        },
        "risk": {
            "max_daily_drawdown_pct": _decimal_text(
                config.risk.max_daily_drawdown_pct
            ),
            "max_total_drawdown_pct": _decimal_text(
                config.risk.max_total_drawdown_pct
            ),
            "max_return_correlation": _decimal_text(
                config.risk.max_return_correlation
            ),
        },
        "data_quality": {
            "required_bars": dict(sorted(config.data_quality.required_bars.items())),
            "max_age_minutes": dict(
                sorted(config.data_quality.max_age_minutes.items())
            ),
            "max_cross_source_deviation_pct": _decimal_text(
                config.data_quality.max_cross_source_deviation_pct
            ),
        },
        "schedule": {
            "timezone": config.schedule.timezone,
            "daily_brief_time": config.schedule.daily_brief_time,
            "event_check_interval_hours": config.schedule.event_check_interval_hours,
        },
    }


def assert_frozen_config(config: AgentConfig) -> None:
    """Reject any decision-policy drift from the approved advisor-v1.1 config."""
    if _normalized_agent_config(config) != _FROZEN_AGENT_CONFIG:
        raise ValidationError(
            DataFailureCode.CONFIG_MISMATCH,
            {
                "actual_rule_version": config.rule_version,
                "expected_rule_version": RULE_VERSION,
            },
        )


def normalized_config_hash(config: AgentConfig) -> str:
    """Hash the approved decision config and fixed validation assumptions."""
    assert_frozen_config(config)
    payload = {
        "agent": _normalized_agent_config(config),
        "validation": {
            "annualization_days": ANNUALIZATION_DAYS,
            "decision_hours_shanghai": list(DECISION_HOURS_SHANGHAI),
            "max_drawdown_gate": _decimal_text(MAX_DRAWDOWN_GATE),
            "max_position_pct": _decimal_text(MAX_POSITION_PCT),
            "max_total_crypto_pct": _decimal_text(MAX_TOTAL_CRYPTO_PCT),
            "min_eligible_windows": MIN_ELIGIBLE_WINDOWS,
            "positive_window_gate": _decimal_text(POSITIVE_WINDOW_GATE),
            "starting_nav": _decimal_text(STARTING_NAV),
            "cost_scenarios": [
                {
                    "name": scenario.name,
                    "fee_rate": _decimal_text(scenario.fee_rate),
                    "slippage_rate": _decimal_text(scenario.slippage_rate),
                }
                for scenario in COST_SCENARIOS
            ],
        },
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


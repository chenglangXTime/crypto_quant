import argparse
import json
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_quant.advisor import InvestmentAdvisorAgent
from crypto_quant.advisor.config import load_agent_config
from main_agent import run_check


APPROVED_VALUATION = [
    {"symbol": "HYPE/USDT", "coin_id": "hyperliquid"},
    {"symbol": "AAVE/USDT", "coin_id": "aave"},
    {"symbol": "SUI/USDT", "coin_id": "sui"},
    {"symbol": "SOL/USDT", "coin_id": "solana"},
    {"symbol": "ORDI/USDT", "coin_id": "ordinals"},
    {"symbol": "FET/USDT", "coin_id": "fetch-ai"},
    {"symbol": "TRUMP/USDT", "coin_id": "official-trump"},
]


def valid_config_raw() -> dict[str, object]:
    return {
        "rule_version": "advisor-v1.1",
        "agent": {
            "strategy_symbols": ["BTC/USDT", "ETH/USDT"],
            "intervals": ["1h", "4h", "1d"],
            "report_interval_hours": 24,
            "timezone_offset": 8,
        },
        "valuation": {
            "max_quote_age_minutes": 30,
            "assets": [dict(item) for item in APPROVED_VALUATION],
        },
    }


def write_valid_config(path: Path, **sections: object) -> None:
    raw = valid_config_raw()
    for key, value in sections.items():
        if isinstance(value, dict) and isinstance(raw.get(key), dict):
            raw[key] = {**raw[key], **value}
        else:
            raw[key] = value
    path.write_text(json.dumps(raw), encoding="utf-8")


def test_personal_config_separates_strategy_and_valuation_assets() -> None:
    config = load_agent_config("config/agent.yaml")

    assert config.rule_version == "advisor-v1.1"
    assert config.strategy_symbols == ("BTC/USDT", "ETH/USDT")
    assert config.symbols == config.strategy_symbols
    assert config.allowed_position_symbols == frozenset(
        {
            "BTC/USDT",
            "ETH/USDT",
            "HYPE/USDT",
            "AAVE/USDT",
            "SUI/USDT",
            "SOL/USDT",
            "ORDI/USDT",
            "FET/USDT",
            "TRUMP/USDT",
        }
    )
    assert config.coin_id_by_symbol["HYPE/USDT"] == "hyperliquid"
    assert config.coin_id_by_symbol["FET/USDT"] == "fetch-ai"
    assert config.portfolio.max_position_pct == Decimal("0.35")
    assert config.portfolio.max_total_crypto_pct == Decimal("0.60")
    assert config.risk.max_daily_drawdown_pct == Decimal("0.05")
    assert config.risk.max_total_drawdown_pct == Decimal("0.10")
    assert config.schedule.daily_brief_time == "08:00"


@pytest.mark.parametrize(
    "valuation",
    [
        [{"symbol": "BTC/USDT", "coin_id": "bitcoin"}],
        [
            {"symbol": "HYPE/USDT", "coin_id": "hyperliquid"},
            {"symbol": "HYPE/USDT", "coin_id": "hyperliquid-2"},
        ],
        [
            {"symbol": "HYPE/USDT", "coin_id": "hyperliquid"},
            {"symbol": "OTHER/USDT", "coin_id": "hyperliquid"},
        ],
        [{"symbol": "HYPE/USD", "coin_id": "hyperliquid"}],
        [{"symbol": "HYPE/USDT", "coin_id": ""}],
    ],
)
def test_config_rejects_ambiguous_valuation_identity(
    tmp_path: Path,
    valuation: list[dict[str, str]],
) -> None:
    path = tmp_path / "invalid.json"
    write_valid_config(
        path,
        valuation={"max_quote_age_minutes": 30, "assets": valuation},
    )

    with pytest.raises(ValueError, match="valuation"):
        load_agent_config(path)


def test_config_rejects_legacy_symbols_key(tmp_path: Path) -> None:
    path = tmp_path / "legacy.json"
    raw = valid_config_raw()
    agent = raw["agent"]
    assert isinstance(agent, dict)
    agent["symbols"] = agent.pop("strategy_symbols")
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(ValueError, match="strategy_symbols"):
        load_agent_config(path)


@pytest.mark.parametrize("missing", ["strategy_symbols", "valuation"])
def test_config_requires_strategy_and_valuation_sections(
    tmp_path: Path,
    missing: str,
) -> None:
    path = tmp_path / "missing.json"
    raw = valid_config_raw()
    if missing == "strategy_symbols":
        agent = raw["agent"]
        assert isinstance(agent, dict)
        agent.pop("strategy_symbols")
    else:
        raw.pop("valuation")
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(ValueError, match=missing):
        load_agent_config(path)


def test_load_agent_config_wires_every_engine_section(tmp_path: Path) -> None:
    path = tmp_path / "agent.json"
    path.write_text(
        """{
          "rule_version": "advisor-v1",
          "agent": {
            "strategy_symbols": ["BTC/USDT", "ETH/USDT"],
            "intervals": ["1h", "4h", "1d"],
            "report_interval_hours": 24,
            "timezone_offset": 8
          },
          "portfolio": {
            "max_position_pct": "0.25",
            "max_total_crypto_pct": "0.50"
          },
          "market_state": {
            "donchian_window_1h": 20,
            "donchian_window_4h": 18,
            "donchian_window_1d": 7,
            "volatility_period": 14,
            "consolidation_threshold": "0.03",
            "high_volatility_threshold": "0.05"
          },
          "signal_fusion": {
            "volatility_reduce_threshold": "0.04",
            "consolidation_reduce_threshold": "0.03",
            "trend_follow_min_confidence": "0.70",
            "cooldown_after_loss_bars": 72
          },
          "risk": {
            "max_daily_drawdown_pct": "0.02",
            "max_total_drawdown_pct": "0.08",
            "max_return_correlation": "0.85"
          },
          "data_quality": {
            "required_bars": {"1h": 25, "4h": 20, "1d": 35},
            "max_age_minutes": {"1h": 120, "4h": 480, "1d": 2880},
            "max_cross_source_deviation_pct": "0.02"
          },
          "valuation": {
            "max_quote_age_minutes": 30,
            "assets": [
              {"symbol": "HYPE/USDT", "coin_id": "hyperliquid"},
              {"symbol": "AAVE/USDT", "coin_id": "aave"},
              {"symbol": "SUI/USDT", "coin_id": "sui"},
              {"symbol": "SOL/USDT", "coin_id": "solana"},
              {"symbol": "ORDI/USDT", "coin_id": "ordinals"},
              {"symbol": "FET/USDT", "coin_id": "fetch-ai"},
              {"symbol": "TRUMP/USDT", "coin_id": "official-trump"}
            ]
          }
        }""",
        encoding="utf-8",
    )

    config = load_agent_config(path)

    assert config.rule_version == "advisor-v1"
    assert config.symbols == ("BTC/USDT", "ETH/USDT")
    assert config.portfolio.max_position_pct == Decimal("0.25")
    assert config.market_state.donchian_window_4h == 18
    assert config.signal_fusion.trend_follow_min_confidence == Decimal("0.70")
    assert config.risk.max_return_correlation == Decimal("0.85")
    assert config.data_quality.required_bars["1d"] == 35
    assert config.data_quality.max_cross_source_deviation_pct == Decimal("0.02")


def test_load_agent_config_rejects_total_limit_below_single_symbol_limit(
    tmp_path: Path,
) -> None:
    path = tmp_path / "invalid.json"
    write_valid_config(
        path,
        portfolio={"max_position_pct": "0.25", "max_total_crypto_pct": "0.20"},
    )

    with pytest.raises(ValueError, match="max_total_crypto_pct"):
        load_agent_config(path)


def test_load_agent_config_rejects_symbols_outside_strategy_scope(tmp_path: Path) -> None:
    path = tmp_path / "invalid-symbol.json"
    write_valid_config(
        path,
        agent={
            "strategy_symbols": ["BTC/USDT", "SOL/USDT"],
            "intervals": ["1h", "4h", "1d"],
            "report_interval_hours": 24,
            "timezone_offset": 8,
        },
    )

    with pytest.raises(ValueError, match="strategy_symbols"):
        load_agent_config(path)


def test_loaded_config_constructs_legacy_advisor_agent(tmp_path: Path) -> None:
    path = tmp_path / "agent.json"
    write_valid_config(path)

    config = load_agent_config(path)
    agent = InvestmentAdvisorAgent(config, state_dir=tmp_path)

    assert agent.config is config


def test_load_agent_config_wires_phase_two_schedule_and_notification(
    tmp_path: Path,
) -> None:
    path = tmp_path / "agent.json"
    write_valid_config(
        path,
        schedule={
            "timezone": "Asia/Shanghai",
            "daily_brief_time": "08:00",
            "event_check_interval_hours": 4,
            "alert_cooldown_hours": 24,
        },
        notification={
            "enabled": True,
            "channel": "serverchan",
            "timeout_seconds": 10,
            "max_payload_bytes": 4000,
        },
        information={"external_sources_enabled": False},
    )

    config = load_agent_config(path)

    assert config.schedule.timezone == "Asia/Shanghai"
    assert config.schedule.daily_brief_time == "08:00"
    assert config.schedule.event_check_interval_hours == 4
    assert config.schedule.alert_cooldown_hours == 24
    assert config.notification.enabled is True
    assert config.notification.channel == "serverchan"
    assert config.notification.timeout_seconds == 10
    assert config.notification.max_payload_bytes == 4000
    assert config.information.external_sources_enabled is False


@pytest.mark.parametrize(
    ("section", "message"),
    [
        ({"schedule": {"timezone": "UTC+8"}}, "timezone"),
        ({"schedule": {"daily_brief_time": "8am"}}, "daily_brief_time"),
        ({"schedule": {"daily_brief_time": "09:00"}}, "daily_brief_time"),
        ({"agent": {"timezone_offset": 7}}, "timezone_offset"),
        ({"schedule": {"event_check_interval_hours": 5}}, "event_check_interval_hours"),
        ({"schedule": {"alert_cooldown_hours": 0}}, "alert_cooldown_hours"),
        ({"notification": {"channel": "email"}}, "channel"),
        ({"notification": {"sendkey": "must-not-be-here"}}, "credential"),
        ({"information": {"external_sources_enabled": True}}, "external information"),
    ],
)
def test_load_agent_config_rejects_unsafe_phase_two_configuration(
    tmp_path: Path,
    section: dict[str, object],
    message: str,
) -> None:
    path = tmp_path / "invalid.json"
    write_valid_config(path, **section)

    with pytest.raises(ValueError, match=message):
        load_agent_config(path)


@pytest.mark.asyncio
async def test_run_check_rejects_unsupported_symbol_before_agent_call(tmp_path: Path) -> None:
    path = tmp_path / "agent.json"
    write_valid_config(path)

    class FakeAgent:
        def __init__(self) -> None:
            self.config = load_agent_config(path)
            self.called = False

        async def run_quick_check(self, symbol: str) -> dict[str, str]:
            self.called = True
            return {"symbol": symbol}

    agent = FakeAgent()
    args = argparse.Namespace(symbol="SOL/USDT", output=None)

    with pytest.raises(ValueError, match="unsupported symbol"):
        await run_check(agent, args)

    assert not agent.called

import argparse
import json
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_quant.advisor import InvestmentAdvisorAgent
from crypto_quant.advisor.config import load_agent_config
from main_agent import run_check


def test_load_agent_config_wires_every_engine_section(tmp_path: Path) -> None:
    path = tmp_path / "agent.json"
    path.write_text(
        """{
          "rule_version": "advisor-v1",
          "agent": {
            "symbols": ["BTC/USDT", "ETH/USDT"],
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
    path.write_text(
        '{"portfolio":{"max_position_pct":"0.25","max_total_crypto_pct":"0.20"}}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="max_total_crypto_pct"):
        load_agent_config(path)


def test_load_agent_config_rejects_symbols_outside_phase_one_scope(tmp_path: Path) -> None:
    path = tmp_path / "invalid-symbol.json"
    path.write_text(
        '{"agent":{"symbols":["BTC/USDT","SOL/USDT"]}}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="symbols"):
        load_agent_config(path)


def test_loaded_config_constructs_legacy_advisor_agent(tmp_path: Path) -> None:
    path = tmp_path / "agent.json"
    path.write_text("{}", encoding="utf-8")

    config = load_agent_config(path)
    agent = InvestmentAdvisorAgent(config, state_dir=tmp_path)

    assert agent.config is config


def test_load_agent_config_wires_phase_two_schedule_and_notification(
    tmp_path: Path,
) -> None:
    path = tmp_path / "agent.json"
    path.write_text(
        json.dumps(
            {
                "schedule": {
                    "timezone": "Asia/Shanghai",
                    "daily_brief_time": "08:00",
                    "event_check_interval_hours": 4,
                    "alert_cooldown_hours": 24,
                },
                "notification": {
                    "enabled": True,
                    "channel": "serverchan",
                    "timeout_seconds": 10,
                    "max_payload_bytes": 4000,
                },
                "information": {"external_sources_enabled": False},
            }
        ),
        encoding="utf-8",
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
    path.write_text(json.dumps(section), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        load_agent_config(path)


@pytest.mark.asyncio
async def test_run_check_rejects_unsupported_symbol_before_agent_call(tmp_path: Path) -> None:
    path = tmp_path / "agent.json"
    path.write_text("{}", encoding="utf-8")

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

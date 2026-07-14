import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from main_agent import brief_to_dict, build_parser, run_brief


def _fixed_brief() -> SimpleNamespace:
    timestamp = datetime(2026, 7, 13, tzinfo=timezone.utc)
    symbol = SimpleNamespace(
        symbol="BTC/USDT",
        price=Decimal("60000"),
        market_state="震荡整理",
        advice_action="观望",
        advice_confidence=Decimal("0.62"),
        trigger="等待 4h/1d 确认",
        risk_level="moderate",
        current_position=Decimal("0.10"),
        target_position=Decimal("0.10"),
        valid_until=timestamp,
        reason="等待高周期确认",
        invalidation=["4h 有效突破"],
        data_quality="good",
        source="FIXTURE",
        source_timestamp=timestamp,
        quality_by_interval={"1h": "good", "4h": "good", "1d": "good"},
        source_timestamps={"1h": timestamp, "4h": timestamp, "1d": timestamp},
    )
    return SimpleNamespace(
        analysis_run_id="run-1",
        rule_version="advisor-v1",
        timestamp=timestamp,
        market_summary="中性",
        symbol_sections=[symbol],
        risk_section=SimpleNamespace(
            overall_risk_level="moderate",
            active_warnings=[],
            data_quality_issues=[],
        ),
        portfolio_section=SimpleNamespace(
            valuation_status="available",
            snapshot_recorded=True,
            total_nav=Decimal("100000"),
            cash_ratio=Decimal("0.90"),
            crypto_ratio=Decimal("0.10"),
        ),
        action_summary="保持观望",
    )


def test_brief_to_dict_preserves_action_contract() -> None:
    brief = _fixed_brief()
    payload = brief_to_dict(brief)
    assert payload["analysis_run_id"] == "run-1"
    assert payload["symbols"][0]["action"] == "观望"
    assert payload["symbols"][0]["current_position_pct"] == "0.10"
    assert payload["symbols"][0]["source_timestamp"] == brief.timestamp.isoformat()
    assert payload["symbols"][0]["trigger"] == "等待 4h/1d 确认"
    assert payload["symbols"][0]["risk_level"] == "moderate"
    assert payload["symbols"][0]["quality_by_interval"] == {
        "1h": "good",
        "4h": "good",
        "1d": "good",
    }
    assert payload["portfolio"]["valuation_status"] == "available"
    assert payload["portfolio"]["total_nav"] == "100000"


def test_brief_to_dict_uses_null_for_unavailable_held_position_ratios() -> None:
    brief = _fixed_brief()
    brief.symbol_sections[0].current_position = None
    brief.symbol_sections[0].target_position = None
    brief.portfolio_section.valuation_status = "unavailable"
    brief.portfolio_section.snapshot_recorded = False

    payload = brief_to_dict(brief)

    assert payload["symbols"][0]["current_position_pct"] is None
    assert payload["symbols"][0]["target_position_pct"] is None
    assert payload["portfolio"]["valuation_status"] == "unavailable"
    assert payload["portfolio"]["total_nav"] is None


@pytest.mark.parametrize(
    "argv",
    [
        ["check", "SOL/USDT"],
        ["position", "add", "SOL/USDT", "1", "10"],
        ["position", "add", "BTC/USDT", "-1", "10"],
        ["position", "add", "BTC/USDT", "1", "-10"],
        ["cash", "-1"],
        ["cash", "1", "--currency", "USD"],
    ],
)
def test_cli_rejects_out_of_scope_or_negative_manual_inputs(argv: list[str]) -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(argv)


@pytest.mark.parametrize("mode", ["daily", "event"])
def test_cli_accepts_one_shot_scheduled_modes(mode: str) -> None:
    args = build_parser().parse_args(["scheduled", mode])

    assert args.command == "scheduled"
    assert args.mode == mode


@pytest.mark.asyncio
async def test_run_brief_json_stdout_is_standalone_document(
    capsys: pytest.CaptureFixture[str],
) -> None:
    brief = _fixed_brief()

    class FakeAgent:
        async def run_daily_cycle(self) -> SimpleNamespace:
            return brief

    await run_brief(
        FakeAgent(),
        SimpleNamespace(format="json", output=None),
    )

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["analysis_run_id"] == "run-1"
    assert "Fetching market data" in captured.err


def test_advisor_package_has_no_execution_imports() -> None:
    files = Path("crypto_quant/advisor").glob("*.py")
    source = "\n".join(path.read_text(encoding="utf-8") for path in files)
    assert "crypto_quant.execution" not in source
    assert "submit_live_order" not in source
    assert "BINANCE_API_SECRET" not in source


def test_advisor_source_has_no_serverchan_credential_literals() -> None:
    files = list(Path("crypto_quant/advisor").glob("*.py"))
    files.extend(Path("scripts").glob("*.py"))
    source = "\n".join(path.read_text(encoding="utf-8") for path in files)

    if re.search(r"SCT[0-9A-Za-z_-]{8,}", source):
        pytest.fail("hard-coded ServerChan credential literal found")

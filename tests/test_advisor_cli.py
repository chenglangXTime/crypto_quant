import json
import re
import asyncio
import hashlib
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

import main_agent
from main_agent import brief_to_dict, build_parser, run_brief, run_position


@pytest.mark.parametrize(
    ("argv", "subcommand"),
    [
        (["validate", "fetch", "--from", "2019-01-01", "--to", "latest"], "fetch"),
        (["validate", "run", "--dataset", "latest"], "run"),
        (["validate", "show", "latest"], "show"),
        (["validate", "diagnose", "--run", "latest"], "diagnose"),
        (["validate", "diagnose-show", "latest"], "diagnose-show"),
    ],
)
def test_validate_cli_parses_approved_commands(
    argv: list[str],
    subcommand: str,
) -> None:
    args = build_parser().parse_args(argv)

    assert args.command == "validate"
    assert args.validate_command == subcommand


def test_validate_show_does_not_construct_live_or_replay_components(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import crypto_quant.advisor_validation.runner as validation_runner

    runs = tmp_path / "advisor-validation" / "runs"
    runs.mkdir(parents=True)
    run_id = "a" * 64
    payload = {
        "schema_version": "advisor-validation-report-v2",
        "validation_run_id": run_id,
        "verdict": "FAIL",
    }
    (runs / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")
    (runs / "latest.json").write_text(json.dumps({"validation_run_id": run_id}), encoding="utf-8")
    monkeypatch.setattr(
        main_agent,
        "InvestmentAdvisorAgent",
        lambda *args, **kwargs: pytest.fail("live agent must not be constructed"),
    )
    monkeypatch.setattr(
        validation_runner,
        "ValidationReplay",
        lambda *args, **kwargs: pytest.fail("replay must not be constructed"),
    )
    monkeypatch.setattr(
        validation_runner,
        "BinanceHistoricalKlineSource",
        lambda *args, **kwargs: pytest.fail("network client must not be constructed"),
    )

    result = asyncio.run(
        main_agent.main_async(["--state-dir", str(tmp_path), "validate", "show", "latest"])
    )

    assert result["verdict"] in {"PASS", "FAIL", "INVALID_DATA"}


def test_diagnose_show_does_not_construct_replay_dataset_or_network(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import crypto_quant.advisor_validation.diagnostic_runner as diagnostic_runner

    payload = {
        "schema_version": "advisor-diagnostic-report-v1",
        "diagnostic_id": "a" * 64,
        "status": "completed",
    }
    monkeypatch.setattr(
        main_agent,
        "load_agent_config",
        lambda *args, **kwargs: pytest.fail("show must not load config"),
    )
    monkeypatch.setattr(
        main_agent,
        "InvestmentAdvisorAgent",
        lambda *args, **kwargs: pytest.fail(
            "live agent must not be constructed"
        ),
    )
    monkeypatch.setattr(
        diagnostic_runner.DiagnosticReportWriter,
        "read",
        lambda self, reference: payload,
    )
    monkeypatch.setattr(
        diagnostic_runner,
        "ValidationReplay",
        lambda *args, **kwargs: pytest.fail(
            "show must not construct replay"
        ),
    )
    monkeypatch.setattr(
        diagnostic_runner,
        "DatasetStore",
        lambda *args, **kwargs: pytest.fail(
            "show must not resolve datasets"
        ),
    )

    result = asyncio.run(
        main_agent.main_async(
            [
                "--state-dir",
                str(tmp_path),
                "validate",
                "diagnose-show",
                "latest",
            ]
        )
    )

    assert result["schema_version"] == "advisor-diagnostic-report-v1"


@pytest.mark.parametrize("validate_command", ["fetch", "run"])
def test_validation_commands_do_not_mutate_live_state(
    tmp_path: Path,
    monkeypatch,
    validate_command: str,
) -> None:
    import crypto_quant.advisor_validation.runner as validation_runner

    protected = (
        "advisor_portfolio.json",
        "advisor_nav_history.json",
        "advisor-alert-state.json",
        "advisor-notifications.jsonl",
        "advisor-runs.jsonl",
    )
    before: dict[str, tuple[str, int]] = {}
    for name in protected:
        path = tmp_path / name
        path.write_bytes(f"sentinel:{name}".encode())
        before[name] = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)

    monkeypatch.setattr(
        main_agent,
        "InvestmentAdvisorAgent",
        lambda *args, **kwargs: pytest.fail("live agent must not be constructed"),
    )
    if validate_command == "fetch":
        manifest = SimpleNamespace(
            dataset_id="d" * 64,
            cutoff=datetime(2026, 7, 15, tzinfo=timezone.utc),
            partitions=(),
        )

        class FakeFetcher:
            def __init__(self, source, store) -> None:
                pass

            async def fetch(self, **kwargs):
                return SimpleNamespace(manifest=manifest)

        monkeypatch.setattr(validation_runner, "HistoricalDatasetFetcher", FakeFetcher)
        monkeypatch.setattr(validation_runner, "BinanceHistoricalKlineSource", object)
        argv = [
            "--state-dir",
            str(tmp_path),
            "validate",
            "fetch",
            "--from",
            "2019-01-01",
            "--to",
            "latest",
        ]
    else:
        replay_result = SimpleNamespace(
            validation_run_id="a" * 64,
            dataset_id="d" * 64,
            verdict=SimpleNamespace(value="FAIL"),
            integrity_failures=(),
        )
        monkeypatch.setattr(
            validation_runner.DatasetStore,
            "resolve",
            lambda self, reference: object(),
        )
        monkeypatch.setattr(
            validation_runner,
            "ValidationReplay",
            lambda config, dataset: SimpleNamespace(run=lambda: replay_result),
        )
        monkeypatch.setattr(
            validation_runner.ValidationReportWriter,
            "write",
            lambda self, result: SimpleNamespace(
                json_path=tmp_path / "validation.json",
                markdown_path=tmp_path / "validation.md",
            ),
        )
        argv = [
            "--state-dir",
            str(tmp_path),
            "validate",
            "run",
            "--dataset",
            "latest",
        ]

    asyncio.run(main_agent.main_async(argv))

    after = {
        name: (
            hashlib.sha256((tmp_path / name).read_bytes()).hexdigest(),
            (tmp_path / name).stat().st_mtime_ns,
        )
        for name in protected
    }
    assert after == before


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
    eth = SimpleNamespace(**vars(symbol))
    eth.symbol = "ETH/USDT"
    position = SimpleNamespace(
        symbol="HYPE/USDT",
        role="valuation_only",
        quantity=Decimal("20"),
        avg_entry_price=Decimal("70"),
        current_price=Decimal("63.6"),
        market_value=Decimal("1272"),
        cost_basis=Decimal("1400"),
        unrealized_pnl=Decimal("-128"),
        position_pct=Decimal("0.01272"),
        quote_quality="single_source",
        quote_sources=("COINGECKO",),
        quote_timestamp=timestamp,
    )
    return SimpleNamespace(
        analysis_run_id="run-1",
        rule_version="advisor-v1",
        timestamp=timestamp,
        market_summary="中性",
        symbol_sections=[symbol, eth],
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
            strategy_ratio=Decimal("0.08728"),
            valuation_only_ratio=Decimal("0.01272"),
            total_unrealized_pnl=Decimal("-128"),
            total_realized_pnl=Decimal("0"),
            max_drawdown_pct=Decimal("0.03"),
            daily_drawdown_pct=Decimal("0.01"),
            days_since_high=2,
            position_count=1,
            positions=(position,),
            portfolio_issue_symbols=("HYPE/USDT",),
            total_crypto_limit_exceeded=False,
            strategy_limit_symbols=(),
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
    assert payload["portfolio"]["strategy_ratio"] == "0.08728"
    assert payload["portfolio"]["valuation_only_ratio"] == "0.01272"
    assert payload["portfolio"]["portfolio_issue_symbols"] == ["HYPE/USDT"]
    assert payload["portfolio"]["total_crypto_limit_exceeded"] is False
    assert payload["portfolio"]["strategy_limit_symbols"] == []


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


def test_brief_json_contains_positions_but_alt_has_no_advice_fields() -> None:
    payload = brief_to_dict(_fixed_brief())

    assert {item["symbol"] for item in payload["symbols"]} == {
        "BTC/USDT",
        "ETH/USDT",
    }
    hype = next(
        item
        for item in payload["portfolio"]["positions"]
        if item["symbol"] == "HYPE/USDT"
    )
    assert hype["role"] == "valuation_only"
    assert {
        "action",
        "target_position_pct",
        "confidence",
        "trigger",
        "market_state",
        "reason",
        "invalidation_conditions",
    }.isdisjoint(hype)


def test_check_rejects_valuation_only_asset() -> None:
    parser = build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args(["check", "HYPE/USDT"])


def test_position_parser_accepts_symbol_then_runtime_whitelist_validates() -> None:
    parser = build_parser()
    args = parser.parse_args(["position", "add", "HYPE/USDT", "20", "70"])

    assert args.symbol == "HYPE/USDT"

    calls: list[tuple[object, ...]] = []
    agent = SimpleNamespace(
        config=SimpleNamespace(
            allowed_position_symbols=frozenset(
                {"BTC/USDT", "ETH/USDT", "HYPE/USDT"}
            )
        ),
        update_manual_position=lambda *_args: calls.append(_args),
    )
    assert run_position(agent, args) == {
        "status": "added",
        "symbol": "HYPE/USDT",
    }
    assert calls == [("HYPE/USDT", Decimal("20"), Decimal("70"))]

    unknown_args = parser.parse_args(
        ["position", "add", "UNKNOWN/USDT", "1", "1"]
    )
    agent.update_manual_position = lambda *_args: pytest.fail(
        "position mutation must not run for an unconfigured symbol"
    )
    with pytest.raises(ValueError, match="unsupported portfolio symbol"):
        run_position(agent, unknown_args)


def test_position_remove_rejects_unconfigured_symbol_before_mutation() -> None:
    parser = build_parser()
    args = parser.parse_args(["position", "remove", "UNKNOWN/USDT"])
    agent = SimpleNamespace(
        config=SimpleNamespace(
            allowed_position_symbols=frozenset({"BTC/USDT", "ETH/USDT"})
        ),
        portfolio=SimpleNamespace(
            remove_position=lambda _symbol: pytest.fail(
                "position mutation must not run for an unconfigured symbol"
            )
        ),
    )

    with pytest.raises(ValueError, match="unsupported portfolio symbol"):
        run_position(agent, args)


def test_profile_parser_accepts_confirmed_lifetime_values() -> None:
    parser = build_parser()

    args = parser.parse_args(["profile", "set", "80000", "200000"])
    show_args = parser.parse_args(["profile", "show"])

    assert args.lifetime_invested == Decimal("80000")
    assert args.lifetime_peak == Decimal("200000")
    assert show_args.profile_cmd == "show"


def test_profile_set_and_show_use_local_profile_facts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    profile = SimpleNamespace(lifetime_invested=None, lifetime_peak=None)

    class FakePortfolio:
        def __init__(self) -> None:
            self.profile = profile

        def set_profile(
            self,
            *,
            lifetime_invested: Decimal,
            lifetime_peak: Decimal,
        ) -> None:
            self.profile = SimpleNamespace(
                lifetime_invested=lifetime_invested,
                lifetime_peak=lifetime_peak,
            )

    agent = SimpleNamespace(portfolio=FakePortfolio())
    set_args = SimpleNamespace(
        profile_cmd="set",
        lifetime_invested=Decimal("80000"),
        lifetime_peak=Decimal("200000"),
    )

    assert main_agent.run_profile(agent, set_args) == {
        "lifetime_invested": "80000",
        "lifetime_peak": "200000",
    }
    assert main_agent.run_profile(
        agent,
        SimpleNamespace(profile_cmd="show"),
    ) == {
        "lifetime_invested": "80000",
        "lifetime_peak": "200000",
    }
    assert "80000" in capsys.readouterr().out


def test_position_list_handles_missing_entry_date(
    capsys: pytest.CaptureFixture[str],
) -> None:
    position = SimpleNamespace(
        quantity=Decimal("20"),
        avg_entry_price=Decimal("70"),
        entry_date=None,
    )
    agent = SimpleNamespace(
        config=SimpleNamespace(
            allowed_position_symbols=frozenset({"HYPE/USDT"}),
            strategy_symbols=("BTC/USDT", "ETH/USDT"),
        ),
        portfolio=SimpleNamespace(
            manual_positions={"HYPE/USDT": position},
            cash=Decimal("9000"),
            quote_currency="USDT",
        ),
    )

    result = run_position(agent, SimpleNamespace(pos_cmd="list"))

    assert result["positions"]["HYPE/USDT"]["quantity"] == "20"
    assert result["positions"]["HYPE/USDT"]["role"] == "valuation_only"
    output = capsys.readouterr().out
    assert "entry: unknown" in output
    assert "valuation_only" in output


@pytest.mark.parametrize(
    "argv",
    [
        ["check", "SOL/USDT"],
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

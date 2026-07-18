from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from crypto_quant.advisor_validation.analytics import (
    GateResult,
    compute_metrics,
)
from crypto_quant.advisor_validation.contracts import (
    COST_SCENARIOS,
    ValidationVerdict,
)
from crypto_quant.advisor_validation.diagnostic_runner import run_diagnostic
from crypto_quant.advisor_validation.replay import (
    ScenarioReplayResult,
    ValidationReplayResult,
    WindowReplayResult,
)
from crypto_quant.advisor_validation.report import ValidationReportWriter
from crypto_quant.advisor_validation.simulation import AuditCounters, NavPoint


UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)
END = datetime(2025, 7, 1, tzinfo=UTC)


def _nav(values: tuple[str, ...]) -> tuple[NavPoint, ...]:
    return tuple(
        NavPoint(
            timestamp=START + timedelta(days=index),
            nav=Decimal(value),
            cash=Decimal("40"),
            allocations={
                "BTC/USDT": Decimal("0.30"),
                "ETH/USDT": Decimal("0.30"),
            },
            drawdown_pct=Decimal("0"),
            market_states={
                "BTC/USDT": "上升趋势",
                "ETH/USDT": "上升趋势",
            },
        )
        for index, value in enumerate(values)
    )


def _scenario(
    run_id: str,
    nav: tuple[NavPoint, ...],
    *,
    scenario: str = "base",
) -> ScenarioReplayResult:
    return ScenarioReplayResult(
        run_id=run_id,
        scenario=scenario,
        advice_count=3,
        metrics=compute_metrics(nav, ()),
        attribution={},
        audit=AuditCounters(advice_count=3),
        fills=(),
        daily_nav=nav,
    )


def _result() -> ValidationReplayResult:
    advisor_nav = _nav(("100", "101", "99"))
    benchmark_nav = _nav(("100", "102", "104"))
    scenarios = {
        item.name: _scenario(
            chr(ord("b") + index) * 64,
            advisor_nav,
            scenario=item.name,
        )
        for index, item in enumerate(COST_SCENARIOS)
    }
    return ValidationReplayResult(
        schema_version="advisor-validation-replay-v1",
        validation_run_id="a" * 64,
        dataset_id="d" * 64,
        rule_version="advisor-v1.1",
        config_hash="c" * 64,
        scenarios={item.name: item for item in COST_SCENARIOS},
        continuous=scenarios,
        benchmarks={
            "base": {
                "risk_matched": _scenario("f" * 64, benchmark_nav),
            }
        },
        windows=(
            WindowReplayResult(
                label="2025-H1",
                start=START,
                end=END,
                eligible=True,
                reason_code="eligible",
                replay=_scenario("e" * 64, advisor_nav),
            ),
        ),
        gates=tuple(
            GateResult(
                name=f"gate-{index}",
                passed=index != 3,
                actual=str(index),
                threshold=">= 0",
                evidence=("evidence",),
            )
            for index in range(1, 7)
        ),
        verdict=ValidationVerdict.FAIL,
        integrity_failures=(),
        maintenance_exclusions=("2025-03-01T00:00:00+00:00",),
    )


def _prepare_report(state_dir: Path) -> None:
    ValidationReportWriter(
        state_dir,
        git_commit="1" * 40,
        python_version="3.13.5",
    ).write(_result())


def _patch_replay(
    monkeypatch,
    *,
    result: ValidationReplayResult,
    resolved: list[str],
) -> None:
    import crypto_quant.advisor_validation.diagnostic_runner as runner

    dataset = SimpleNamespace(
        manifest=SimpleNamespace(
            dataset_id="d" * 64,
            cutoff=END,
        ),
        load_bars=lambda symbol: (),
    )

    def resolve(self, reference: str):
        resolved.append(reference)
        return dataset

    monkeypatch.setattr(runner.DatasetStore, "resolve", resolve)
    monkeypatch.setattr(
        runner,
        "ValidationReplay",
        lambda config, dataset, trace_collector: SimpleNamespace(
            run=lambda: result
        ),
    )


def test_runner_uses_only_report_dataset_and_is_byte_deterministic(
    tmp_path: Path,
    monkeypatch,
) -> None:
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
        before[name] = (
            hashlib.sha256(path.read_bytes()).hexdigest(),
            path.stat().st_mtime_ns,
        )
    _prepare_report(tmp_path)
    resolved: list[str] = []
    _patch_replay(monkeypatch, result=_result(), resolved=resolved)

    first = run_diagnostic(
        config=SimpleNamespace(),
        state_dir=tmp_path,
        run_reference="latest",
    )
    first_bytes = Path(first["json_report"]).read_bytes()
    second = run_diagnostic(
        config=SimpleNamespace(),
        state_dir=tmp_path,
        run_reference="latest",
    )

    assert resolved == ["d" * 64, "d" * 64]
    assert first["diagnostic_id"] == second["diagnostic_id"]
    assert Path(second["json_report"]).read_bytes() == first_bytes
    assert first["status"] == "completed"
    after = {
        name: (
            hashlib.sha256((tmp_path / name).read_bytes()).hexdigest(),
            (tmp_path / name).stat().st_mtime_ns,
        )
        for name in protected
    }
    assert after == before


def test_baseline_mismatch_returns_invalid_data_without_artifact(
    tmp_path: Path,
    monkeypatch,
) -> None:
    _prepare_report(tmp_path)
    resolved: list[str] = []
    mismatch = replace(_result(), config_hash="9" * 64)
    _patch_replay(monkeypatch, result=mismatch, resolved=resolved)

    payload = run_diagnostic(
        config=SimpleNamespace(),
        state_dir=tmp_path,
        run_reference="latest",
    )

    assert payload == {
        "status": "error",
        "verdict": "INVALID_DATA",
        "error_code": "DIAGNOSTIC_BASELINE_MISMATCH",
    }
    assert not (
        tmp_path / "advisor-validation" / "diagnostics" / "latest.json"
    ).exists()


def test_cli_diagnose_has_no_dataset_argument() -> None:
    from main_agent import build_parser

    args = build_parser().parse_args(
        ["validate", "diagnose", "--run", "latest"]
    )

    assert args.run == "latest"
    assert not hasattr(args, "dataset")

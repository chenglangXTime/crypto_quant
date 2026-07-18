from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_quant.advisor_validation.analytics import PerformanceMetrics, StateAttribution
from crypto_quant.advisor_validation.contracts import (
    COST_SCENARIOS,
    GateResult,
    ValidationVerdict,
)
from crypto_quant.advisor_validation.replay import (
    ScenarioReplayResult,
    ValidationReplayResult,
    WindowReplayResult,
)
from crypto_quant.advisor_validation.report import ReportError, ValidationReportWriter
from crypto_quant.advisor_validation.simulation import AuditCounters


def _metrics() -> PerformanceMetrics:
    return PerformanceMetrics(
        total_return=Decimal("0.12"),
        annualized_return=Decimal("0.10"),
        annualized_volatility=Decimal("0.20"),
        max_drawdown=Decimal("0.08"),
        recovery_days=12,
        sharpe=None,
        calmar=Decimal("1.25"),
        turnover=Decimal("0.30"),
        executed_notional=Decimal("30000"),
        fee_cost=Decimal("30"),
        slippage_cost=Decimal("15"),
    )


def _result() -> ValidationReplayResult:
    scenario = ScenarioReplayResult(
        run_id="b" * 64,
        scenario="base",
        advice_count=10,
        metrics=_metrics(),
        attribution={
            "BTC/USDT": {"上升趋势": StateAttribution(3, Decimal("0.75"), Decimal("0.08"))}
        },
        audit=AuditCounters(advice_count=10),
        fills=(),
        daily_nav=(),
    )
    gates = tuple(
        GateResult(f"gate-{index}", index != 6, str(index), ">= 0", ("evidence",))
        for index in range(1, 7)
    )
    return ValidationReplayResult(
        schema_version="advisor-validation-replay-v1",
        validation_run_id="a" * 64,
        dataset_id="d" * 64,
        rule_version="advisor-v1.1",
        config_hash="c" * 64,
        scenarios={item.name: item for item in COST_SCENARIOS},
        continuous={item.name: scenario for item in COST_SCENARIOS},
        benchmarks={"base": {"risk_matched": scenario}},
        windows=(
            WindowReplayResult(
                "2024-H1",
                datetime(2024, 1, 1, tzinfo=timezone.utc),
                datetime(2024, 7, 1, tzinfo=timezone.utc),
                True,
                "eligible",
                scenario,
            ),
        ),
        gates=gates,
        verdict=ValidationVerdict.FAIL,
        integrity_failures=(),
        maintenance_exclusions=("2019-03-12T02:00:00+00:00",),
    )


def test_report_is_canonical_complete_and_locally_resolvable(tmp_path: Path) -> None:
    writer = ValidationReportWriter(
        tmp_path,
        git_commit="1234567890abcdef",
        python_version="3.13.5",
    )

    artifacts = writer.write(_result())
    payload = json.loads(artifacts.json_path.read_text(encoding="utf-8"))
    markdown = artifacts.markdown_path.read_text(encoding="utf-8")

    assert payload["schema_version"] == "advisor-validation-report-v2"
    assert payload["validation_run_id"] == "a" * 64
    assert payload["provenance"] == {
        "config_hash": "c" * 64,
        "dataset_id": "d" * 64,
        "git_commit": "1234567890abcdef",
        "python_version": "3.13.5",
        "rule_version": "advisor-v1.1",
    }
    assert set(payload["results"]) == {
        "benchmarks",
        "continuous",
        "regimes",
        "windows",
    }
    assert len(payload["gates"]) == 6
    assert payload["verdict"] == "FAIL"
    assert payload["results"]["continuous"]["base"]["metrics"]["total_return"] == "0.12"
    assert payload["results"]["continuous"]["base"]["metrics"]["sharpe"] is None
    assert "fills" not in payload["results"]["continuous"]["base"]
    assert "daily_nav" not in payload["results"]["continuous"]["base"]
    assert payload["results"]["continuous"]["base"]["evidence_summary"] == {
        "daily_nav_count": 0,
        "daily_nav_end": None,
        "daily_nav_start": None,
        "fill_count": 0,
        "first_fill_time": None,
        "last_fill_time": None,
    }
    assert set(payload["assumptions"]["costs"]) == {"base", "stress", "extreme"}
    assert "T+1h" in payload["assumptions"]["fill"]
    assert len(payload["limitations"]) == 6
    assert payload["data_exclusions"] == {
        "count": 1,
        "hours": ["2019-03-12T02:00:00+00:00"],
        "policy": "BINANCE_VERIFIED_MAINTENANCE_NO_SYNTHETIC_BARS",
    }
    assert writer.read("latest") == payload
    assert writer.read("a" * 64) == payload
    assert "gate-6" in markdown
    assert "research evidence" in markdown
    assert "buy now" not in markdown.lower()
    assert "sell now" not in markdown.lower()


def test_report_default_provenance_resolves_a_real_git_commit(tmp_path: Path) -> None:
    payload = json.loads(
        ValidationReportWriter(tmp_path).write(_result()).json_path.read_text(encoding="utf-8")
    )

    assert re.fullmatch(r"[0-9a-f]{40,64}", payload["provenance"]["git_commit"])


def test_report_failures_expose_only_stable_redacted_codes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    writer = ValidationReportWriter(tmp_path)

    def fail_serialization(*args, **kwargs):
        raise RuntimeError("https://host/path?token=secret&api_key=sendkey")

    monkeypatch.setattr(writer, "_serialize", fail_serialization)
    with pytest.raises(ReportError) as captured:
        writer.write(_result())

    public = json.dumps(captured.value.to_public_dict(), sort_keys=True)
    lowered = (str(captured.value) + public).lower()
    assert captured.value.code == "REPORT_SERIALIZATION_FAILED"
    for forbidden in ("sendkey", "token", "secret", "api_key", "http://", "https://"):
        assert forbidden not in lowered

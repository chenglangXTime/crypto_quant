from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_quant.advisor_validation.analytics import (
    GateResult,
    compute_metrics,
)
from crypto_quant.advisor_validation.contracts import (
    COST_SCENARIOS,
    ValidationVerdict,
)
from crypto_quant.advisor_validation.diagnostic_analytics import (
    DiagnosticAnalyticsError,
    EVIDENCE_FAMILIES,
    analyze_diagnostics,
    verify_baseline_parity,
)
from crypto_quant.advisor_validation.diagnostic_events import (
    DiagnosticFill,
    EpisodeEvidence,
    FillMarkout,
)
from crypto_quant.advisor_validation.diagnostic_trace import DecisionTrace
from crypto_quant.advisor_validation.replay import (
    ScenarioReplayResult,
    ValidationReplayResult,
    WindowReplayResult,
)
from crypto_quant.advisor_validation.report import ValidationReportWriter
from crypto_quant.advisor_validation.simulation import (
    AuditCounters,
    NavPoint,
    SimulatedFill,
)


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
    gates = tuple(
        GateResult(
            name=f"gate-{index}",
            passed=index != 3,
            actual=str(index),
            threshold=">= 0",
            evidence=("evidence",),
        )
        for index in range(1, 7)
    )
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
        gates=gates,
        verdict=ValidationVerdict.FAIL,
        integrity_failures=(),
        maintenance_exclusions=("2025-03-01T00:00:00+00:00",),
    )


def _report_payload(tmp_path: Path) -> dict[str, object]:
    artifacts = ValidationReportWriter(
        tmp_path,
        git_commit="1" * 40,
        python_version="3.13.5",
    ).write(_result())
    return json.loads(artifacts.json_path.read_text(encoding="utf-8"))


def _episode() -> EpisodeEvidence:
    fill = SimulatedFill(
        advice_run_id="advice-1",
        symbol="BTC/USDT",
        side="buy",
        decision_time=START,
        eligible_fill_time=START + timedelta(hours=1),
        target_pct=Decimal("0.30"),
        quantity=Decimal("1"),
        reference_price=Decimal("100"),
        fill_price=Decimal("100.05"),
        executed_notional=Decimal("100.05"),
        fee=Decimal("0.10005"),
        slippage_cost=Decimal("0.05"),
        reason_code="entry",
    )
    markouts = tuple(
        FillMarkout(
            hours=hours,
            status="available",
            observation_time=fill.eligible_fill_time
            + timedelta(hours=hours),
            observation_close=Decimal("95"),
            return_from_reference=Decimal("-0.05"),
        )
        for hours in (24, 72, 168)
    )
    return EpisodeEvidence(
        replay_label="2025-H1",
        scenario="base",
        symbol="BTC/USDT",
        start=fill.eligible_fill_time,
        end=END,
        duration_hours=Decimal("100"),
        closed=False,
        fills=(DiagnosticFill(fill=fill, markouts=markouts),),
        fill_count=1,
        entry_count=1,
        add_count=0,
        reduce_count=0,
        exit_count=0,
        gross_pnl=Decimal("-5"),
        net_pnl=Decimal("-5.15005"),
        total_fee=fill.fee,
        total_slippage=fill.slippage_cost,
        gross_buy_notional=Decimal("100"),
        favorable_excursion=Decimal("1"),
        adverse_excursion=Decimal("-6"),
        favorable_excursion_ratio=Decimal("0.01"),
        adverse_excursion_ratio=Decimal("-0.06"),
        max_allocation=Decimal("0.30"),
        average_allocation=Decimal("0.30"),
        state_time_shares={"上升趋势": Decimal("1")},
        decision_category_counts={"上升趋势:增加": 1},
        mark_price=Decimal("95"),
    )


def _trace() -> DecisionTrace:
    return DecisionTrace(
        replay_label="2025-H1",
        scenario="base",
        advice_run_id="advice-1",
        decision_time=START,
        symbol="BTC/USDT",
        market_state="上升趋势",
        action="增加",
        allocation_before=Decimal("0"),
        candidate_target=Decimal("0.35"),
        risk_target=Decimal("0.35"),
        approved_target=Decimal("0.30"),
        data_veto=False,
        valuation_veto=False,
        risk_breaker=False,
        correlation_veto=False,
        portfolio_cap_applied=True,
        reason="structured evidence",
    )


def test_baseline_parity_accepts_exact_pinned_contract(
    tmp_path: Path,
) -> None:
    parity = verify_baseline_parity(
        report_payload=_report_payload(tmp_path),
        replay_result=_result(),
    )

    assert parity.matched is True
    assert parity.validation_run_id == "a" * 64
    assert len(parity.analytical_hash) == 64


@pytest.mark.parametrize(
    "mutator",
    (
        lambda payload: payload["provenance"].update(dataset_id="b" * 64),
        lambda payload: payload.update(verdict="PASS"),
        lambda payload: payload["gates"][0].update(actual="0.99"),
        lambda payload: payload["results"]["continuous"]["base"][
            "metrics"
        ].update(sharpe="99"),
    ),
)
def test_baseline_parity_fails_closed_on_any_analytical_change(
    tmp_path: Path,
    mutator: Callable[[dict[str, object]], object],
) -> None:
    payload = _report_payload(tmp_path)
    mutator(payload)

    with pytest.raises(DiagnosticAnalyticsError) as captured:
        verify_baseline_parity(payload, _result())

    assert captured.value.code == "DIAGNOSTIC_BASELINE_MISMATCH"


def test_failure_evidence_and_risk_matched_gap_are_deterministic(
    tmp_path: Path,
) -> None:
    result = _result()

    analysis = analyze_diagnostics(
        report_payload=_report_payload(tmp_path),
        replay_result=result,
        episodes=(_episode(),),
        traces=(_trace(),),
    )

    assert analysis.eligible_windows == ("2025-H1",)
    assert analysis.negative_windows == ("2025-H1",)
    assert set(analysis.families) == set(EVIDENCE_FAMILIES)
    entry = analysis.families["entry_timing"]
    assert entry.by_window["2025-H1"]["buy_markout_72h"] == Decimal("-0.05")
    assert entry.directional_windows[
        "buy_markout_72h"
    ].supporting_windows == ("2025-H1",)
    assert analysis.benchmark_gap.by_window["2025-H1"] == Decimal("-0.05")
    assert "parameter" not in json.dumps(
        analysis.to_dict(),
        sort_keys=True,
    ).lower()


def test_all_eligible_windows_keep_positive_and_negative_groups(
    tmp_path: Path,
) -> None:
    result = _result()
    positive = _scenario("1" * 64, _nav(("100", "101", "102")))
    negative = _scenario("2" * 64, _nav(("100", "99", "98")))
    windows = tuple(
        WindowReplayResult(
            label=f"window-{index:02d}",
            start=START,
            end=END,
            eligible=True,
            reason_code="eligible",
            replay=positive if index % 2 else negative,
        )
        for index in range(11)
    )
    expanded = replace(result, windows=windows)
    payload = _report_payload(tmp_path)
    payload["results"]["windows"] = json.loads(
        expanded.to_canonical_json()
    )["windows"]

    analysis = analyze_diagnostics(
        report_payload=payload,
        replay_result=expanded,
        episodes=(),
        traces=(),
    )

    assert len(analysis.eligible_windows) == 11
    assert len(analysis.positive_windows) == 5
    assert len(analysis.negative_windows) == 6
    serialized = json.dumps(analysis.to_dict(), sort_keys=True).lower()
    for forbidden in ("parameter", "optimal", "recommended_value"):
        assert forbidden not in serialized


def test_missing_risk_matched_timestamp_fails_closed(
    tmp_path: Path,
) -> None:
    result = _result()
    risk_matched = result.benchmarks["base"]["risk_matched"]
    incomplete = replace(risk_matched, daily_nav=risk_matched.daily_nav[:-1])
    mismatched = replace(
        result,
        benchmarks={"base": {"risk_matched": incomplete}},
    )
    payload = _report_payload(tmp_path)
    payload["results"]["benchmarks"] = json.loads(
        mismatched.to_canonical_json()
    )["benchmarks"]

    with pytest.raises(DiagnosticAnalyticsError) as captured:
        analyze_diagnostics(
            report_payload=payload,
            replay_result=mismatched,
            episodes=(),
            traces=(),
        )

    assert captured.value.code == "DIAGNOSTIC_BASELINE_MISMATCH"

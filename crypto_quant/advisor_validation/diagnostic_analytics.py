"""Baseline parity and deterministic advisor failure-evidence aggregation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Mapping, Sequence, cast

from crypto_quant.advisor_validation.diagnostic_events import EpisodeEvidence
from crypto_quant.advisor_validation.diagnostic_trace import DecisionTrace
from crypto_quant.advisor_validation.replay import (
    ValidationReplayResult,
    WindowReplayResult,
)
from crypto_quant.advisor_validation.simulation import NavPoint


EVIDENCE_FAMILIES = (
    "entry_timing",
    "exit_timing",
    "churn_cost_drag",
    "sizing_path",
    "regime_exposure",
    "portfolio_interaction",
)


class DiagnosticAnalyticsError(Exception):
    """Stable fail-closed diagnostic analytics error."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

    def to_public_dict(self) -> dict[str, str]:
        return {"error_code": self.code}


@dataclass(frozen=True, slots=True)
class BaselineParity:
    validation_run_id: str
    dataset_id: str
    rule_version: str
    config_hash: str
    matched: bool
    analytical_hash: str


@dataclass(frozen=True, slots=True)
class DirectionalWindows:
    supporting_windows: tuple[str, ...]
    contradicting_windows: tuple[str, ...]


MetricValue = Decimal | int | None


@dataclass(frozen=True, slots=True)
class EvidenceFamilySummary:
    name: str
    by_window: Mapping[str, Mapping[str, MetricValue]]
    directional_windows: Mapping[str, DirectionalWindows]


@dataclass(frozen=True, slots=True)
class BenchmarkGapSummary:
    aligned_day_count: int
    cumulative_active_return: Decimal
    by_window: Mapping[str, Decimal]
    drawdown_gap_by_window: Mapping[str, Decimal]
    advisor_average_exposure: Decimal
    benchmark_average_exposure: Decimal


@dataclass(frozen=True, slots=True)
class DiagnosticAnalysis:
    parity: BaselineParity
    eligible_windows: tuple[str, ...]
    positive_windows: tuple[str, ...]
    negative_windows: tuple[str, ...]
    episode_count: int
    families: Mapping[str, EvidenceFamilySummary]
    benchmark_gap: BenchmarkGapSummary

    def to_dict(self) -> dict[str, Any]:
        return cast(dict[str, Any], _json_value(self))


def verify_baseline_parity(
    report_payload: Mapping[str, Any],
    replay_result: ValidationReplayResult,
) -> BaselineParity:
    """Require exact analytical equality with one pinned validation report."""
    try:
        report_contract = _report_baseline_contract(report_payload)
        replay_contract = _replay_baseline_contract(replay_result)
        report_json = _canonical_json(report_contract)
        replay_json = _canonical_json(replay_contract)
    except (KeyError, TypeError, ValueError) as exc:
        raise DiagnosticAnalyticsError(
            "DIAGNOSTIC_BASELINE_MISMATCH"
        ) from exc
    if report_json != replay_json:
        raise DiagnosticAnalyticsError("DIAGNOSTIC_BASELINE_MISMATCH")
    provenance = report_contract["provenance"]
    assert isinstance(provenance, dict)
    return BaselineParity(
        validation_run_id=str(report_contract["validation_run_id"]),
        dataset_id=str(provenance["dataset_id"]),
        rule_version=str(provenance["rule_version"]),
        config_hash=str(provenance["config_hash"]),
        matched=True,
        analytical_hash=hashlib.sha256(
            report_json.encode("utf-8")
        ).hexdigest(),
    )


def analyze_diagnostics(
    *,
    report_payload: Mapping[str, Any],
    replay_result: ValidationReplayResult,
    episodes: Sequence[EpisodeEvidence],
    traces: Sequence[DecisionTrace],
) -> DiagnosticAnalysis:
    """Aggregate facts without searching for or recommending parameters."""
    parity = verify_baseline_parity(report_payload, replay_result)
    eligible = tuple(
        window
        for window in replay_result.windows
        if window.eligible and window.replay is not None
    )
    eligible_labels = tuple(window.label for window in eligible)
    positive = tuple(
        window.label
        for window in eligible
        if window.replay is not None
        and window.replay.metrics.total_return > 0
    )
    negative = tuple(
        window.label
        for window in eligible
        if window.replay is not None
        and window.replay.metrics.total_return <= 0
    )
    families = _evidence_families(
        episodes=episodes,
        traces=traces,
        eligible_labels=eligible_labels,
    )
    return DiagnosticAnalysis(
        parity=parity,
        eligible_windows=eligible_labels,
        positive_windows=positive,
        negative_windows=negative,
        episode_count=len(episodes),
        families=families,
        benchmark_gap=_benchmark_gap(replay_result, eligible),
    )


def _report_baseline_contract(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    provenance = payload["provenance"]
    results = payload["results"]
    assert isinstance(provenance, Mapping)
    assert isinstance(results, Mapping)
    return {
        "validation_run_id": payload["validation_run_id"],
        "provenance": {
            "config_hash": provenance["config_hash"],
            "dataset_id": provenance["dataset_id"],
            "rule_version": provenance["rule_version"],
        },
        "verdict": payload["verdict"],
        "integrity_failures": payload["integrity_failures"],
        "gates": payload["gates"],
        "continuous": _metrics_by_name(results["continuous"]),
        "benchmarks": {
            scenario: _metrics_by_name(paths)
            for scenario, paths in results["benchmarks"].items()
        },
        "windows": tuple(
            _report_window_contract(window)
            for window in results["windows"]
        ),
        "maintenance_exclusions": payload["data_exclusions"]["hours"],
    }


def _replay_baseline_contract(
    result: ValidationReplayResult,
) -> dict[str, Any]:
    payload = json.loads(result.to_canonical_json())
    return {
        "validation_run_id": payload["validation_run_id"],
        "provenance": {
            "config_hash": payload["config_hash"],
            "dataset_id": payload["dataset_id"],
            "rule_version": payload["rule_version"],
        },
        "verdict": payload["verdict"],
        "integrity_failures": payload["integrity_failures"],
        "gates": payload["gates"],
        "continuous": _metrics_by_name(payload["continuous"]),
        "benchmarks": {
            scenario: _metrics_by_name(paths)
            for scenario, paths in payload["benchmarks"].items()
        },
        "windows": tuple(
            _replay_window_contract(window)
            for window in payload["windows"]
        ),
        "maintenance_exclusions": payload["maintenance_exclusions"],
    }


def _metrics_by_name(paths: Mapping[str, Any]) -> dict[str, Any]:
    return {
        name: path["metrics"]
        for name, path in sorted(paths.items())
    }


def _report_window_contract(window: Mapping[str, Any]) -> dict[str, Any]:
    replay = window["replay"]
    return {
        "label": window["label"],
        "start": window["start"],
        "end": window["end"],
        "eligible": window["eligible"],
        "reason_code": window["reason_code"],
        "metrics": replay["metrics"] if replay is not None else None,
    }


def _replay_window_contract(window: Mapping[str, Any]) -> dict[str, Any]:
    return _report_window_contract(window)


def _evidence_families(
    *,
    episodes: Sequence[EpisodeEvidence],
    traces: Sequence[DecisionTrace],
    eligible_labels: Sequence[str],
) -> dict[str, EvidenceFamilySummary]:
    by_family: dict[str, dict[str, dict[str, MetricValue]]] = {
        name: {} for name in EVIDENCE_FAMILIES
    }
    states = sorted(
        {
            state
            for episode in episodes
            for state in episode.state_time_shares
        }
    )
    for label in eligible_labels:
        window_episodes = tuple(
            episode
            for episode in episodes
            if episode.replay_label == label
            and episode.scenario == "base"
        )
        window_traces = tuple(
            trace
            for trace in traces
            if trace.replay_label == label and trace.scenario == "base"
        )
        by_family["entry_timing"][label] = {
            f"buy_markout_{hours}h": _weighted_markout(
                window_episodes,
                side="buy",
                hours=hours,
            )
            for hours in (24, 72, 168)
        }
        by_family["entry_timing"][label]["early_adverse_excursion"] = sum(
            (episode.adverse_excursion for episode in window_episodes),
            Decimal("0"),
        )
        by_family["exit_timing"][label] = {
            f"sell_markout_{hours}h": _weighted_markout(
                window_episodes,
                side="sell",
                hours=hours,
            )
            for hours in (24, 72, 168)
        }
        by_family["exit_timing"][label]["net_pnl"] = sum(
            (episode.net_pnl for episode in window_episodes),
            Decimal("0"),
        )
        total_fee = sum(
            (episode.total_fee for episode in window_episodes),
            Decimal("0"),
        )
        total_slippage = sum(
            (episode.total_slippage for episode in window_episodes),
            Decimal("0"),
        )
        gross_buy = sum(
            (episode.gross_buy_notional for episode in window_episodes),
            Decimal("0"),
        )
        by_family["churn_cost_drag"][label] = {
            "fill_count": sum(
                episode.fill_count for episode in window_episodes
            ),
            "fee_cost": total_fee,
            "slippage_cost": total_slippage,
            "cost_drag": total_fee + total_slippage,
            "cost_to_gross_buy_notional": (
                (total_fee + total_slippage) / gross_buy
                if gross_buy > 0
                else None
            ),
        }
        by_family["sizing_path"][label] = {
            "add_markout_72h": _weighted_markout(
                window_episodes,
                side="buy",
                hours=72,
                additions_only=True,
            ),
        }
        by_family["regime_exposure"][label] = {
            f"state_pnl:{state}": sum(
                (
                    episode.net_pnl
                    * episode.state_time_shares.get(state, Decimal("0"))
                    for episode in window_episodes
                ),
                Decimal("0"),
            )
            for state in states
        }
        by_family["portfolio_interaction"][label] = {
            "risk_breaker_count": sum(
                trace.risk_breaker for trace in window_traces
            ),
            "correlation_veto_count": sum(
                trace.correlation_veto for trace in window_traces
            ),
            "portfolio_cap_count": sum(
                trace.portfolio_cap_applied for trace in window_traces
            ),
            "overlap_target": _average_overlap(window_traces),
        }
    return {
        name: EvidenceFamilySummary(
            name=name,
            by_window=by_window,
            directional_windows=_directional_windows(by_window),
        )
        for name, by_window in by_family.items()
    }


def _weighted_markout(
    episodes: Sequence[EpisodeEvidence],
    *,
    side: str,
    hours: int,
    additions_only: bool = False,
) -> Decimal | None:
    numerator = Decimal("0")
    denominator = Decimal("0")
    for episode in episodes:
        buy_seen = False
        for diagnostic_fill in episode.fills:
            fill = diagnostic_fill.fill
            is_add = fill.side == "buy" and buy_seen
            if fill.side == "buy":
                buy_seen = True
            if fill.side != side or (additions_only and not is_add):
                continue
            markout = next(
                item
                for item in diagnostic_fill.markouts
                if item.hours == hours
            )
            if (
                markout.status != "available"
                or markout.return_from_reference is None
            ):
                continue
            numerator += (
                markout.return_from_reference * fill.executed_notional
            )
            denominator += fill.executed_notional
    return numerator / denominator if denominator > 0 else None


def _directional_windows(
    by_window: Mapping[str, Mapping[str, MetricValue]],
) -> dict[str, DirectionalWindows]:
    metric_names = sorted(
        {
            metric
            for metrics in by_window.values()
            for metric in metrics
            if _has_direction(metric)
        }
    )
    result: dict[str, DirectionalWindows] = {}
    for metric in metric_names:
        supporting: list[str] = []
        contradicting: list[str] = []
        for label, metrics in by_window.items():
            value = metrics.get(metric)
            if not isinstance(value, Decimal):
                continue
            adverse = (
                value > 0
                if metric.startswith("sell_markout_")
                or metric == "cost_drag"
                else value < 0
            )
            (supporting if adverse else contradicting).append(label)
        result[metric] = DirectionalWindows(
            supporting_windows=tuple(supporting),
            contradicting_windows=tuple(contradicting),
        )
    return result


def _has_direction(metric: str) -> bool:
    return (
        metric.startswith("buy_markout_")
        or metric.startswith("sell_markout_")
        or metric.startswith("add_markout_")
        or metric.startswith("state_pnl:")
        or metric in {"cost_drag", "net_pnl", "early_adverse_excursion"}
    )


def _average_overlap(traces: Sequence[DecisionTrace]) -> Decimal | None:
    by_time: dict[datetime, dict[str, Decimal]] = {}
    for trace in traces:
        by_time.setdefault(trace.decision_time, {})[
            trace.symbol
        ] = trace.approved_target
    overlaps = tuple(
        min(targets.values())
        for targets in by_time.values()
        if len(targets) >= 2 and all(value > 0 for value in targets.values())
    )
    return (
        sum(overlaps, Decimal("0")) / Decimal(len(overlaps))
        if overlaps
        else None
    )


def _benchmark_gap(
    result: ValidationReplayResult,
    eligible: Sequence[WindowReplayResult],
) -> BenchmarkGapSummary:
    try:
        advisor = tuple(result.continuous["base"].daily_nav)
        benchmark = tuple(
            result.benchmarks["base"]["risk_matched"].daily_nav
        )
    except KeyError as exc:
        raise DiagnosticAnalyticsError(
            "DIAGNOSTIC_BASELINE_MISMATCH"
        ) from exc
    advisor_by_time = {point.timestamp: point for point in advisor}
    benchmark_by_time = {point.timestamp: point for point in benchmark}
    if (
        len(advisor_by_time) < 2
        or set(advisor_by_time) != set(benchmark_by_time)
    ):
        raise DiagnosticAnalyticsError("DIAGNOSTIC_BASELINE_MISMATCH")
    times = sorted(advisor_by_time)
    by_window: dict[str, Decimal] = {}
    drawdown_gap: dict[str, Decimal] = {}
    for window in eligible:
        window_times = tuple(
            instant
            for instant in times
            if window.start <= instant < window.end
        )
        if len(window_times) < 2:
            raise DiagnosticAnalyticsError(
                "DIAGNOSTIC_BASELINE_MISMATCH"
            )
        by_window[window.label] = _growth(
            tuple(advisor_by_time[item] for item in window_times)
        ) - _growth(
            tuple(benchmark_by_time[item] for item in window_times)
        )
        drawdown_gap[window.label] = max(
            advisor_by_time[item].drawdown_pct for item in window_times
        ) - max(
            benchmark_by_time[item].drawdown_pct for item in window_times
        )
    return BenchmarkGapSummary(
        aligned_day_count=len(times),
        cumulative_active_return=(
            _growth(tuple(advisor_by_time[item] for item in times))
            - _growth(tuple(benchmark_by_time[item] for item in times))
        ),
        by_window=by_window,
        drawdown_gap_by_window=drawdown_gap,
        advisor_average_exposure=_average_exposure(advisor),
        benchmark_average_exposure=_average_exposure(benchmark),
    )


def _growth(points: Sequence[NavPoint]) -> Decimal:
    if len(points) < 2 or points[0].nav <= 0:
        raise DiagnosticAnalyticsError("DIAGNOSTIC_BASELINE_MISMATCH")
    return cast(
        Decimal,
        points[-1].nav / points[0].nav - Decimal("1"),
    )


def _average_exposure(points: Sequence[NavPoint]) -> Decimal:
    if not points:
        raise DiagnosticAnalyticsError("DIAGNOSTIC_BASELINE_MISMATCH")
    return sum(
        (
            sum(point.allocations.values(), Decimal("0"))
            for point in points
        ),
        Decimal("0"),
    ) / Decimal(len(points))


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _json_value(value: Any) -> Any:
    if is_dataclass(value):
        return {
            field.name: _json_value(getattr(value, field.name))
            for field in fields(value)
        }
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, Mapping):
        return {
            str(key): _json_value(item)
            for key, item in sorted(
                value.items(),
                key=lambda pair: str(pair[0]),
            )
        }
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value

"""Fail-closed orchestration for frozen advisor failure attribution."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence, cast

from crypto_quant.advisor.config import AgentConfig
from crypto_quant.advisor_validation.contracts import (
    RULE_VERSION,
    STRATEGY_SYMBOLS,
)
from crypto_quant.advisor_validation.diagnostic_analytics import (
    DiagnosticAnalyticsError,
    analyze_diagnostics,
    verify_baseline_parity,
)
from crypto_quant.advisor_validation.diagnostic_events import (
    DiagnosticEventError,
    EpisodeEvidence,
    build_holding_episodes,
)
from crypto_quant.advisor_validation.diagnostic_report import (
    DiagnosticReportError,
    DiagnosticReportWriter,
)
from crypto_quant.advisor_validation.diagnostic_trace import (
    DecisionTrace,
    ReplayTraceCollector,
)
from crypto_quant.advisor_validation.errors import ValidationError
from crypto_quant.advisor_validation.history_data import DatasetStore
from crypto_quant.advisor_validation.replay import (
    ScenarioReplayResult,
    ValidationReplay,
    ValidationReplayResult,
)
from crypto_quant.advisor_validation.report import (
    ReportError,
    ValidationReportWriter,
)
from crypto_quant.data.models import KlineData


class DiagnosticRunnerError(Exception):
    """Stable internal runner rejection."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

    def to_public_dict(self) -> dict[str, str]:
        return {"error_code": self.code}


def run_diagnostic(
    *,
    config: AgentConfig,
    state_dir: Path,
    run_reference: str,
) -> dict[str, Any]:
    """Attribute exactly one existing frozen validation baseline."""
    try:
        report_payload = ValidationReportWriter(state_dir).read(
            run_reference
        )
        provenance = _mapping(report_payload, "provenance")
        if provenance.get("rule_version") != RULE_VERSION:
            raise DiagnosticRunnerError(
                "DIAGNOSTIC_RULE_VERSION_MISMATCH"
            )
        dataset_id = _required_text(provenance, "dataset_id")
        dataset = DatasetStore(
            state_dir / "advisor-validation" / "datasets"
        ).resolve(dataset_id)
        if dataset.manifest.dataset_id != dataset_id:
            raise DiagnosticRunnerError(
                "DIAGNOSTIC_DATASET_MISMATCH"
            )

        collector = ReplayTraceCollector()
        replay_result = ValidationReplay(
            config,
            dataset,
            trace_collector=collector,
        ).run()
        verify_baseline_parity(report_payload, replay_result)

        bars_by_symbol = {
            symbol: dataset.load_bars(symbol)
            for symbol in STRATEGY_SYMBOLS
        }
        episodes = _all_episodes(
            result=replay_result,
            traces=collector.records,
            bars_by_symbol=bars_by_symbol,
            replay_end=dataset.manifest.cutoff,
        )
        analysis = analyze_diagnostics(
            report_payload=report_payload,
            replay_result=replay_result,
            episodes=episodes,
            traces=collector.records,
        )
        artifacts = DiagnosticReportWriter(state_dir).write(
            analysis,
            episodes=episodes,
            integrity_failures=replay_result.integrity_failures,
            maintenance_exclusions=(
                replay_result.maintenance_exclusions
            ),
        )
        payload = DiagnosticReportWriter(state_dir).read(
            artifacts.json_path.stem
        )
        return {
            "status": "completed",
            "diagnostic_id": payload["diagnostic_id"],
            "validation_run_id": (
                replay_result.validation_run_id
            ),
            "dataset_id": replay_result.dataset_id,
            "json_report": str(artifacts.json_path),
            "markdown_report": str(artifacts.markdown_path),
            "episode_count": len(episodes),
        }
    except (
        DiagnosticAnalyticsError,
        DiagnosticEventError,
        DiagnosticReportError,
        DiagnosticRunnerError,
        ReportError,
        ValidationError,
    ) as exc:
        return {
            "status": "error",
            "verdict": "INVALID_DATA",
            **exc.to_public_dict(),
        }
    except (KeyError, TypeError, ValueError):
        return _invalid_data("DIAGNOSTIC_INVALID_BASELINE")
    except Exception:
        return _invalid_data("DIAGNOSTIC_FAILED")


def show_diagnostic(
    *,
    state_dir: Path,
    reference: str,
) -> dict[str, object]:
    """Resolve an existing report without config, data, replay, or network."""
    return cast(
        dict[str, object],
        DiagnosticReportWriter(state_dir).read(reference),
    )


def _all_episodes(
    *,
    result: ValidationReplayResult,
    traces: Sequence[DecisionTrace],
    bars_by_symbol: Mapping[str, Sequence[KlineData]],
    replay_end: datetime,
) -> tuple[EpisodeEvidence, ...]:
    episodes: list[EpisodeEvidence] = []
    for scenario_name, scenario in sorted(
        result.continuous.items()
    ):
        episodes.extend(
            _population_episodes(
                label="continuous",
                scenario_name=scenario_name,
                scenario=scenario,
                traces=traces,
                bars_by_symbol=bars_by_symbol,
                replay_end=replay_end,
            )
        )
    for window in result.windows:
        if not window.eligible or window.replay is None:
            continue
        episodes.extend(
            _population_episodes(
                label=window.label,
                scenario_name="base",
                scenario=window.replay,
                traces=traces,
                bars_by_symbol=bars_by_symbol,
                replay_end=window.end,
            )
        )
    return tuple(episodes)


def _population_episodes(
    *,
    label: str,
    scenario_name: str,
    scenario: ScenarioReplayResult,
    traces: Sequence[DecisionTrace],
    bars_by_symbol: Mapping[str, Sequence[KlineData]],
    replay_end: datetime,
) -> tuple[EpisodeEvidence, ...]:
    episodes = cast(
        tuple[EpisodeEvidence, ...],
        build_holding_episodes(
            replay_label=label,
            scenario=scenario_name,
            fills=scenario.fills,
            traces=traces,
            bars_by_symbol=bars_by_symbol,
            replay_end=replay_end,
        ),
    )
    if sum(item.fill_count for item in episodes) != len(
        scenario.fills
    ):
        raise DiagnosticRunnerError(
            "DIAGNOSTIC_FILL_COVERAGE_MISMATCH"
        )
    return episodes


def _mapping(
    payload: Mapping[str, object],
    key: str,
) -> Mapping[str, object]:
    value = payload[key]
    if not isinstance(value, Mapping):
        raise DiagnosticRunnerError(
            "DIAGNOSTIC_INVALID_BASELINE"
        )
    return value


def _required_text(
    payload: Mapping[str, object],
    key: str,
) -> str:
    value = payload[key]
    if not isinstance(value, str) or not value:
        raise DiagnosticRunnerError(
            "DIAGNOSTIC_INVALID_BASELINE"
        )
    return value


def _invalid_data(code: str) -> dict[str, str]:
    return {
        "status": "error",
        "verdict": "INVALID_DATA",
        "error_code": code,
    }

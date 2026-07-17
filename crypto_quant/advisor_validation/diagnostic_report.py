"""Deterministic, compact artifacts for advisor failure attribution."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import uuid4

from crypto_quant.advisor_validation.diagnostic_analytics import (
    DiagnosticAnalysis,
    EVIDENCE_FAMILIES,
)
from crypto_quant.advisor_validation.diagnostic_events import (
    MARKOUT_HOURS,
    MAX_DIAGNOSTIC_EPISODES,
    EpisodeEvidence,
)


DIAGNOSTIC_REPORT_SCHEMA = "advisor-diagnostic-report-v1"
MAX_DIAGNOSTIC_BYTES = 10 * 1024 * 1024
_DIAGNOSTIC_ID = re.compile(r"[0-9a-f]{64}")


class DiagnosticReportError(Exception):
    """Redacted diagnostic artifact failure with a stable public code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

    def to_public_dict(self) -> dict[str, str]:
        return {"error_code": self.code}


@dataclass(frozen=True, slots=True)
class DiagnosticArtifacts:
    """Paths published for one completed diagnostic run."""

    json_path: Path
    markdown_path: Path
    latest_path: Path


class DiagnosticReportWriter:
    """Publish and resolve read-only advisor diagnostic evidence."""

    def __init__(self, state_dir: Path) -> None:
        self.diagnostics_dir = (
            state_dir / "advisor-validation" / "diagnostics"
        )
        self.latest_path = self.diagnostics_dir / "latest.json"

    def write(
        self,
        analysis: DiagnosticAnalysis,
        *,
        episodes: Sequence[EpisodeEvidence],
        integrity_failures: Sequence[str] = (),
        maintenance_exclusions: Sequence[str] = (),
    ) -> DiagnosticArtifacts:
        """Publish JSON and Markdown, replacing the latest index last."""
        episode_rows = tuple(episodes)
        if (
            analysis.episode_count > MAX_DIAGNOSTIC_EPISODES
            or len(episode_rows) > MAX_DIAGNOSTIC_EPISODES
        ):
            raise DiagnosticReportError(
                "DIAGNOSTIC_EVENT_LIMIT_EXCEEDED"
            )
        if analysis.episode_count != len(episode_rows):
            raise DiagnosticReportError(
                "DIAGNOSTIC_EVENT_COUNT_MISMATCH"
            )
        diagnostic_id = _diagnostic_id(analysis)
        if not _DIAGNOSTIC_ID.fullmatch(diagnostic_id):
            raise DiagnosticReportError("DIAGNOSTIC_INVALID_ID")
        try:
            payload = self._payload(
                diagnostic_id=diagnostic_id,
                analysis=analysis,
                episodes=episode_rows,
                integrity_failures=integrity_failures,
                maintenance_exclusions=maintenance_exclusions,
            )
            json_content = self._serialize(payload) + "\n"
            markdown_content = self._markdown(payload)
            latest_content = self._serialize(
                {"diagnostic_id": diagnostic_id}
            ) + "\n"
            if len(json_content.encode("utf-8")) >= MAX_DIAGNOSTIC_BYTES:
                raise DiagnosticReportError(
                    "DIAGNOSTIC_SERIALIZATION_FAILED"
                )
        except DiagnosticReportError:
            raise
        except Exception as exc:
            raise DiagnosticReportError(
                "DIAGNOSTIC_SERIALIZATION_FAILED"
            ) from exc

        json_path = self.diagnostics_dir / f"{diagnostic_id}.json"
        markdown_path = self.diagnostics_dir / f"{diagnostic_id}.md"
        artifacts = DiagnosticArtifacts(
            json_path=json_path,
            markdown_path=markdown_path,
            latest_path=self.latest_path,
        )
        self._publish(
            (
                (json_path, json_content),
                (markdown_path, markdown_content),
                (self.latest_path, latest_content),
            )
        )
        return artifacts

    def read(self, reference: str) -> dict[str, object]:
        """Read existing local evidence without replay or data resolution."""
        diagnostic_id = self._resolve_reference(reference)
        try:
            payload = json.loads(
                (
                    self.diagnostics_dir / f"{diagnostic_id}.json"
                ).read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            raise DiagnosticReportError("DIAGNOSTIC_NOT_FOUND") from exc
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version")
            != DIAGNOSTIC_REPORT_SCHEMA
            or payload.get("diagnostic_id") != diagnostic_id
        ):
            raise DiagnosticReportError(
                "DIAGNOSTIC_INVALID_ARTIFACT"
            )
        return payload

    def _resolve_reference(self, reference: str) -> str:
        if reference != "latest":
            if not _DIAGNOSTIC_ID.fullmatch(reference):
                raise DiagnosticReportError("DIAGNOSTIC_INVALID_ID")
            return reference
        try:
            index = json.loads(
                self.latest_path.read_text(encoding="utf-8")
            )
            diagnostic_id = index["diagnostic_id"]
        except (
            OSError,
            json.JSONDecodeError,
            KeyError,
            TypeError,
        ) as exc:
            raise DiagnosticReportError("DIAGNOSTIC_NOT_FOUND") from exc
        if (
            not isinstance(diagnostic_id, str)
            or not _DIAGNOSTIC_ID.fullmatch(diagnostic_id)
        ):
            raise DiagnosticReportError(
                "DIAGNOSTIC_INVALID_ARTIFACT"
            )
        return diagnostic_id

    @staticmethod
    def _serialize(payload: object) -> str:
        return json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    @staticmethod
    def _payload(
        *,
        diagnostic_id: str,
        analysis: DiagnosticAnalysis,
        episodes: Sequence[EpisodeEvidence],
        integrity_failures: Sequence[str],
        maintenance_exclusions: Sequence[str],
    ) -> dict[str, object]:
        analysis_payload = analysis.to_dict()
        return {
            "schema_version": DIAGNOSTIC_REPORT_SCHEMA,
            "diagnostic_id": diagnostic_id,
            "status": "completed",
            "provenance": {
                "validation_run_id": (
                    analysis.parity.validation_run_id
                ),
                "dataset_id": analysis.parity.dataset_id,
                "rule_version": analysis.parity.rule_version,
                "config_hash": analysis.parity.config_hash,
                "fixed_markout_hours": list(MARKOUT_HOURS),
                "event_limit": MAX_DIAGNOSTIC_EPISODES,
            },
            "baseline_parity": analysis_payload["parity"],
            "eligible_windows": analysis_payload["eligible_windows"],
            "positive_windows": analysis_payload["positive_windows"],
            "negative_windows": analysis_payload["negative_windows"],
            "episode_count": analysis.episode_count,
            "evidence_families": analysis_payload["families"],
            "benchmark_gap": analysis_payload["benchmark_gap"],
            "episodes": [_json_value(item) for item in episodes],
            "data_exclusions": list(maintenance_exclusions),
            "integrity_failures": list(integrity_failures),
            "limitations": {
                "markouts": "hindsight_only",
                "excursions": "hindsight_only",
                "counterfactuals": "not_proven",
                "optimization": "not_performed",
                "use": "research_evidence_only",
                "execution": "not_an_execution_instruction",
            },
        }

    @staticmethod
    def _markdown(payload: Mapping[str, object]) -> str:
        provenance = payload["provenance"]
        parity = payload["baseline_parity"]
        benchmark = payload["benchmark_gap"]
        families = payload["evidence_families"]
        assert isinstance(provenance, Mapping)
        assert isinstance(parity, Mapping)
        assert isinstance(benchmark, Mapping)
        assert isinstance(families, Mapping)
        lines = [
            "# Advisor Failure Attribution",
            "",
            f"- Diagnostic ID: `{payload['diagnostic_id']}`",
            (
                "- Validation run: "
                f"`{provenance['validation_run_id']}`"
            ),
            f"- Dataset: `{provenance['dataset_id']}`",
            f"- Rule version: `{provenance['rule_version']}`",
            f"- Baseline parity: **{parity['matched']}**",
            "",
            "## Fixed evidence families",
            "",
            "| Family | Supporting windows | Contradicting windows |",
            "| --- | --- | --- |",
        ]
        for name in EVIDENCE_FAMILIES:
            family = families[name]
            assert isinstance(family, Mapping)
            directional = family["directional_windows"]
            assert isinstance(directional, Mapping)
            supporting = sorted(
                {
                    label
                    for item in directional.values()
                    if isinstance(item, Mapping)
                    for label in item.get("supporting_windows", [])
                }
            )
            contradicting = sorted(
                {
                    label
                    for item in directional.values()
                    if isinstance(item, Mapping)
                    for label in item.get(
                        "contradicting_windows",
                        [],
                    )
                }
            )
            lines.append(
                f"| {name} | {', '.join(supporting) or 'none'} | "
                f"{', '.join(contradicting) or 'none'} |"
            )
        lines.extend(
            (
                "",
                "## Risk-matched benchmark gap",
                "",
                (
                    "- Cumulative active return: "
                    f"`{benchmark['cumulative_active_return']}`"
                ),
                (
                    "- Aligned daily observations: "
                    f"`{benchmark['aligned_day_count']}`"
                ),
                "",
                "## Limitations",
                "",
                (
                    "- Markouts and excursions are hindsight-only "
                    "diagnostic evidence."
                ),
                (
                    "- This report does not prove counterfactual "
                    "performance."
                ),
                (
                    "- No tuning or value selection was performed."
                ),
                (
                    "- This is research evidence, not an execution "
                    "instruction."
                ),
            )
        )
        return "\n".join(lines) + "\n"

    def _publish(
        self,
        files: Sequence[tuple[Path, str]],
    ) -> None:
        temporary: list[tuple[Path, Path]] = []
        published_new: list[Path] = []
        try:
            self.diagnostics_dir.mkdir(parents=True, exist_ok=True)
            for path, content in files:
                temp = path.with_name(
                    f".{path.name}.{uuid4().hex}.tmp"
                )
                _write_temporary(temp, content)
                temporary.append((temp, path))
            for temp, path in temporary:
                existed = path.exists()
                os.replace(temp, path)
                if not existed:
                    published_new.append(path)
        except OSError as exc:
            for path in reversed(published_new):
                try:
                    path.unlink()
                except OSError:
                    pass
            raise DiagnosticReportError(
                "DIAGNOSTIC_WRITE_FAILED"
            ) from exc
        finally:
            for temp, _ in temporary:
                if temp.exists():
                    try:
                        temp.unlink()
                    except OSError:
                        pass


def _diagnostic_id(analysis: DiagnosticAnalysis) -> str:
    parity = analysis.parity
    identity = {
        "schema_version": DIAGNOSTIC_REPORT_SCHEMA,
        "validation_run_id": parity.validation_run_id,
        "dataset_id": parity.dataset_id,
        "rule_version": parity.rule_version,
        "config_hash": parity.config_hash,
        "analytical_hash": parity.analytical_hash,
        "markout_hours": MARKOUT_HOURS,
        "evidence_families": EVIDENCE_FAMILIES,
        "event_limit": MAX_DIAGNOSTIC_EPISODES,
    }
    canonical = json.dumps(
        identity,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _write_temporary(path: Path, content: str) -> None:
    with path.open("x", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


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

"""Canonical local artifacts for advisor historical-validation evidence."""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from crypto_quant.advisor_validation.replay import ValidationReplayResult


REPORT_SCHEMA_VERSION = "advisor-validation-report-v2"
_RUN_ID = re.compile(r"[0-9a-f]{64}")
_GIT_COMMIT = re.compile(r"[0-9a-f]{40,64}")
_LIMITATIONS = (
    "Historical results do not guarantee future performance.",
    "Validation covers BTC/USDT and ETH/USDT only.",
    "The dataset uses public Binance market data.",
    "Fees and slippage are modeled assumptions, not guaranteed execution costs.",
    "No parameter optimization occurred during validation.",
    "The output is research evidence and not an execution instruction.",
)


class ReportError(Exception):
    """Redacted operational failure with a stable public code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

    def to_public_dict(self) -> dict[str, str]:
        return {"error_code": self.code}


@dataclass(frozen=True, slots=True)
class ReportArtifacts:
    """Paths written for one completed validation run."""

    json_path: Path
    markdown_path: Path
    latest_path: Path


class ValidationReportWriter:
    """Write and resolve deterministic reports under isolated validation state."""

    def __init__(
        self,
        state_dir: Path,
        *,
        git_commit: str | None = None,
        python_version: str | None = None,
    ) -> None:
        self.runs_dir = state_dir / "advisor-validation" / "runs"
        self.git_commit = git_commit
        self.python_version = python_version

    def write(self, result: ValidationReplayResult) -> ReportArtifacts:
        """Atomically publish JSON/Markdown and update the local index last."""
        if not _RUN_ID.fullmatch(result.validation_run_id):
            raise ReportError("REPORT_INVALID_RUN_ID")
        try:
            payload = self._payload(result)
            json_content = self._serialize(payload) + "\n"
            markdown_content = self._markdown(payload)
            latest_content = self._serialize({"validation_run_id": result.validation_run_id}) + "\n"
        except ReportError:
            raise
        except Exception as exc:
            raise ReportError("REPORT_SERIALIZATION_FAILED") from exc

        self.runs_dir.mkdir(parents=True, exist_ok=True)
        json_path = self.runs_dir / f"{result.validation_run_id}.json"
        markdown_path = self.runs_dir / f"{result.validation_run_id}.md"
        latest_path = self.runs_dir / "latest.json"
        try:
            _atomic_write(json_path, json_content)
            _atomic_write(markdown_path, markdown_content)
            _atomic_write(latest_path, latest_content)
        except OSError as exc:
            raise ReportError("REPORT_WRITE_FAILED") from exc
        return ReportArtifacts(json_path, markdown_path, latest_path)

    def read(self, reference: str) -> dict[str, object]:
        """Read only an existing local report; never resolve data or run replay."""
        try:
            run_id = self._resolve_reference(reference)
            payload = json.loads((self.runs_dir / f"{run_id}.json").read_text(encoding="utf-8"))
        except ReportError:
            raise
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            raise ReportError("REPORT_NOT_FOUND") from exc
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") != REPORT_SCHEMA_VERSION
            or payload.get("validation_run_id") != run_id
        ):
            raise ReportError("REPORT_INVALID_ARTIFACT")
        return payload

    def _resolve_reference(self, reference: str) -> str:
        if reference != "latest":
            if not _RUN_ID.fullmatch(reference):
                raise ReportError("REPORT_INVALID_RUN_ID")
            return reference
        try:
            index = json.loads((self.runs_dir / "latest.json").read_text(encoding="utf-8"))
            run_id = index["validation_run_id"]
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ReportError("REPORT_NOT_FOUND") from exc
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise ReportError("REPORT_INVALID_ARTIFACT")
        return run_id

    def _payload(self, result: ValidationReplayResult) -> dict[str, object]:
        replay = json.loads(result.to_canonical_json())
        continuous = replay["continuous"]
        regimes = {name: path["attribution"] for name, path in continuous.items()}
        for path in continuous.values():
            _compact_scenario_evidence(path)
        for scenarios in replay["benchmarks"].values():
            for path in scenarios.values():
                _compact_scenario_evidence(path)
        for window in replay["windows"]:
            if window["replay"] is not None:
                _compact_scenario_evidence(window["replay"])
        return {
            "schema_version": REPORT_SCHEMA_VERSION,
            "validation_run_id": result.validation_run_id,
            "provenance": {
                "config_hash": result.config_hash,
                "dataset_id": result.dataset_id,
                "git_commit": self.git_commit or _current_git_commit(),
                "python_version": self.python_version or platform.python_version(),
                "rule_version": result.rule_version,
            },
            "assumptions": {
                "costs": replay["scenarios"],
                "fill": "Advice at T; eligible execution uses only the exact T+1h open.",
                "starting_nav_usdt": "100000",
                "daily_nav_schedule": "08:00 Asia/Shanghai",
            },
            "results": {
                "continuous": continuous,
                "windows": replay["windows"],
                "regimes": regimes,
                "benchmarks": replay["benchmarks"],
            },
            "gates": replay["gates"],
            "verdict": replay["verdict"],
            "integrity_failures": replay["integrity_failures"],
            "data_exclusions": {
                "count": len(result.maintenance_exclusions),
                "hours": list(result.maintenance_exclusions),
                "policy": "BINANCE_VERIFIED_MAINTENANCE_NO_SYNTHETIC_BARS",
            },
            "limitations": list(_LIMITATIONS),
        }

    @staticmethod
    def _serialize(payload: object) -> str:
        return json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    @staticmethod
    def _markdown(payload: dict[str, object]) -> str:
        provenance = payload["provenance"]
        assert isinstance(provenance, dict)
        lines = [
            "# Advisor Historical Validation",
            "",
            f"- Run ID: `{payload['validation_run_id']}`",
            f"- Dataset ID: `{provenance['dataset_id']}`",
            f"- Rule version: `{provenance['rule_version']}`",
            f"- Verdict: **{payload['verdict']}**",
            "",
            "## Gate evidence",
            "",
        ]
        gates = payload["gates"]
        assert isinstance(gates, list)
        for gate in gates:
            assert isinstance(gate, dict)
            status = "PASS" if gate["passed"] else "FAIL"
            lines.append(
                f"- {gate['name']}: {status}; actual={gate['actual']}; "
                f"threshold={gate['threshold']}"
            )
        lines.extend(("", "## Limitations", ""))
        limitations = payload["limitations"]
        assert isinstance(limitations, list)
        lines.extend(f"- {item}" for item in limitations)
        return "\n".join(lines) + "\n"


def _atomic_write(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _current_git_commit() -> str:
    try:
        completed = subprocess.run(
            ("/usr/bin/git", "rev-parse", "HEAD"),
            check=True,
            capture_output=True,
            text=True,
        )
        value = completed.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return value if _GIT_COMMIT.fullmatch(value) else "unknown"


def _compact_scenario_evidence(path: dict[str, Any]) -> None:
    """Retain deterministic audit evidence without embedding every time-series row."""
    fills = path.pop("fills")
    daily_nav = path.pop("daily_nav")
    path["evidence_summary"] = {
        "daily_nav_count": len(daily_nav),
        "daily_nav_end": daily_nav[-1]["timestamp"] if daily_nav else None,
        "daily_nav_start": daily_nav[0]["timestamp"] if daily_nav else None,
        "fill_count": len(fills),
        "first_fill_time": fills[0]["eligible_fill_time"] if fills else None,
        "last_fill_time": fills[-1]["eligible_fill_time"] if fills else None,
    }

"""Isolated CLI dispatch for read-only advisor historical validation."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from typing import Any, cast

from crypto_quant.advisor.config import AgentConfig
from crypto_quant.advisor_validation.diagnostic_report import (
    DiagnosticReportError,
    DiagnosticReportWriter,
)
from crypto_quant.advisor_validation.diagnostic_runner import (
    run_diagnostic,
)
from crypto_quant.advisor_validation.errors import ValidationError
from crypto_quant.advisor_validation.history_data import (
    BinanceHistoricalKlineSource,
    DatasetStore,
    HistoricalDatasetFetcher,
)
from crypto_quant.advisor_validation.replay import ValidationReplay
from crypto_quant.advisor_validation.report import ReportError, ValidationReportWriter


def validation_dataset_root(state_dir: Path) -> Path:
    """Return the validation-only immutable dataset cache path."""
    return state_dir / "advisor-validation" / "datasets"


async def run_validate(
    args: argparse.Namespace,
    *,
    config: AgentConfig | None,
    state_dir: Path,
) -> dict[str, Any]:
    """Dispatch validation before any live-agent object is constructed."""
    try:
        if args.validate_command == "show":
            payload = cast(
                dict[str, Any],
                ValidationReportWriter(state_dir).read(args.reference),
            )
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return payload
        if args.validate_command == "diagnose-show":
            payload = cast(
                dict[str, Any],
                DiagnosticReportWriter(state_dir).read(args.reference),
            )
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return payload

        store = DatasetStore(validation_dataset_root(state_dir))
        if args.validate_command == "fetch":
            source = BinanceHistoricalKlineSource()
            dataset = await HistoricalDatasetFetcher(source, store).fetch(
                start=args.from_date,
                end=args.to_date,
            )
            payload = {
                "status": "success",
                "dataset_id": dataset.manifest.dataset_id,
                "cutoff": dataset.manifest.cutoff.isoformat(),
                "partition_count": len(dataset.manifest.partitions),
            }
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return payload

        if args.validate_command == "run":
            if config is None:
                raise ReportError("VALIDATION_CONFIG_REQUIRED")
            dataset = store.resolve(args.dataset)
            result = ValidationReplay(config, dataset).run()
            artifacts = ValidationReportWriter(state_dir).write(result)
            payload = {
                "status": "completed",
                "validation_run_id": result.validation_run_id,
                "dataset_id": result.dataset_id,
                "verdict": result.verdict.value,
                "json_report": str(artifacts.json_path),
                "markdown_report": str(artifacts.markdown_path),
                "integrity_failures": list(result.integrity_failures),
            }
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return payload
        if args.validate_command == "diagnose":
            if config is None:
                raise ReportError("VALIDATION_CONFIG_REQUIRED")
            payload = run_diagnostic(
                config=config,
                state_dir=state_dir,
                run_reference=args.run,
            )
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            return payload
        raise ReportError("VALIDATION_UNKNOWN_COMMAND")
    except ValidationError as exc:
        payload = {
            "status": "error",
            "verdict": "INVALID_DATA",
            **exc.to_public_dict(),
        }
    except ReportError as exc:
        payload = {
            "status": "error",
            "verdict": "INVALID_DATA",
            **exc.to_public_dict(),
        }
    except DiagnosticReportError as exc:
        payload = {
            "status": "error",
            "verdict": "INVALID_DATA",
            **exc.to_public_dict(),
        }
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return payload


def parse_validation_end(value: str) -> date | str:
    """Parse an inclusive user date or the explicit latest cutoff marker."""
    if value == "latest":
        return value
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD or latest") from exc

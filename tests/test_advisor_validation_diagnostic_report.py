from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

import crypto_quant.advisor_validation.diagnostic_report as diagnostic_report
from crypto_quant.advisor_validation.diagnostic_analytics import (
    BaselineParity,
    BenchmarkGapSummary,
    DiagnosticAnalysis,
    DirectionalWindows,
    EVIDENCE_FAMILIES,
    EvidenceFamilySummary,
)
from crypto_quant.advisor_validation.diagnostic_events import (
    DiagnosticFill,
    EpisodeEvidence,
    FillMarkout,
)
from crypto_quant.advisor_validation.diagnostic_report import (
    DiagnosticReportError,
    DiagnosticReportWriter,
    decode_episode_evidence,
)
from crypto_quant.advisor_validation.simulation import SimulatedFill


UTC = timezone.utc
START = datetime(2025, 1, 1, tzinfo=UTC)
END = datetime(2025, 7, 1, tzinfo=UTC)


def _analysis() -> DiagnosticAnalysis:
    families = {
        name: EvidenceFamilySummary(
            name=name,
            by_window={"2025-H1": {"signed_evidence": Decimal("-0.05")}},
            directional_windows={
                "signed_evidence": DirectionalWindows(
                    supporting_windows=("2025-H1",),
                    contradicting_windows=(),
                )
            },
        )
        for name in EVIDENCE_FAMILIES
    }
    return DiagnosticAnalysis(
        parity=BaselineParity(
            validation_run_id="a" * 64,
            dataset_id="d" * 64,
            rule_version="advisor-v1.1",
            config_hash="c" * 64,
            matched=True,
            analytical_hash="e" * 64,
        ),
        eligible_windows=("2025-H1",),
        positive_windows=(),
        negative_windows=("2025-H1",),
        episode_count=1,
        families=families,
        benchmark_gap=BenchmarkGapSummary(
            aligned_day_count=181,
            cumulative_active_return=Decimal("-0.05"),
            by_window={"2025-H1": Decimal("-0.05")},
            drawdown_gap_by_window={"2025-H1": Decimal("0.01")},
            advisor_average_exposure=Decimal("0.55"),
            benchmark_average_exposure=Decimal("0.60"),
        ),
    )


def _episode() -> EpisodeEvidence:
    return EpisodeEvidence(
        replay_label="2025-H1",
        scenario="base",
        symbol="BTC/USDT",
        start=START,
        end=END,
        duration_hours=Decimal("100"),
        closed=False,
        fills=(),
        fill_count=1,
        entry_count=1,
        add_count=0,
        reduce_count=0,
        exit_count=0,
        gross_pnl=Decimal("-5"),
        net_pnl=Decimal("-5.1"),
        total_fee=Decimal("0.1"),
        total_slippage=Decimal("0.05"),
        gross_buy_notional=Decimal("100"),
        favorable_excursion=Decimal("1"),
        adverse_excursion=Decimal("-6"),
        favorable_excursion_ratio=Decimal("0.01"),
        adverse_excursion_ratio=Decimal("-0.06"),
        max_allocation=Decimal("0.30"),
        average_allocation=Decimal("0.25"),
        state_time_shares={"上升趋势": Decimal("1")},
        decision_category_counts={"上升趋势:增加": 1},
        mark_price=Decimal("95"),
    )


def _diagnostic_fill() -> DiagnosticFill:
    fill = SimulatedFill(
        advice_run_id="b" * 64,
        symbol="BTC/USDT",
        side="buy",
        decision_time=START,
        eligible_fill_time=START + timedelta(hours=1),
        target_pct=Decimal("0.30"),
        quantity=Decimal("0.00123456"),
        reference_price=Decimal("100000.12345678"),
        fill_price=Decimal("100050.12351851"),
        executed_notional=Decimal("123.5185802468"),
        fee=Decimal("0.1235185802468"),
        slippage_cost=Decimal("0.0617284716"),
        reason_code="structured-diagnostic-reason-" + "x" * 160,
    )
    return DiagnosticFill(
        fill=fill,
        markouts=tuple(
            FillMarkout(
                hours=hours,
                status="available",
                observation_time=fill.eligible_fill_time
                + timedelta(hours=hours),
                observation_close=Decimal("99000.12345678"),
                return_from_reference=Decimal("-0.01"),
            )
            for hours in (24, 72, 168)
        ),
    )


def test_diagnostic_report_is_deterministic_complete_and_parameter_free(
    tmp_path: Path,
) -> None:
    writer = DiagnosticReportWriter(tmp_path)
    first = writer.write(
        _analysis(),
        episodes=(_episode(),),
        integrity_failures=(),
        maintenance_exclusions=("2025-03-01T00:00:00Z",),
    )
    first_bytes = first.json_path.read_bytes()
    second = writer.write(
        _analysis(),
        episodes=(_episode(),),
        integrity_failures=(),
        maintenance_exclusions=("2025-03-01T00:00:00Z",),
    )

    assert second.json_path.read_bytes() == first_bytes
    payload = writer.read("latest")
    assert payload["schema_version"] == "advisor-diagnostic-report-v1"
    assert payload["baseline_parity"]["matched"] is True
    assert set(payload["evidence_families"]) == set(EVIDENCE_FAMILIES)
    assert payload["limitations"]["markouts"] == "hindsight_only"
    assert decode_episode_evidence(payload)[0]["symbol"] == "BTC/USDT"
    assert payload["data_exclusions"] == ["2025-03-01T00:00:00Z"]
    assert first.json_path.stat().st_size < 10 * 1024 * 1024
    assert writer.read(payload["diagnostic_id"]) == payload
    serialized = json.dumps(payload, sort_keys=True).lower()
    for forbidden in (
        "parameter_recommendations",
        "optimal_parameter",
        "recommended_value",
        "buy now",
        "sell now",
    ):
        assert forbidden not in serialized


def test_report_over_event_limit_fails_without_replacing_latest(
    tmp_path: Path,
) -> None:
    writer = DiagnosticReportWriter(tmp_path)
    original = writer.write(_analysis(), episodes=(_episode(),))
    before = original.latest_path.read_bytes()
    oversized = replace(_analysis(), episode_count=10_001)

    with pytest.raises(DiagnosticReportError) as captured:
        writer.write(oversized, episodes=(_episode(),) * 10_001)

    assert captured.value.code == "DIAGNOSTIC_EVENT_LIMIT_EXCEEDED"
    assert original.latest_path.read_bytes() == before


def test_read_rejects_invalid_reference_corrupt_index_and_schema(
    tmp_path: Path,
) -> None:
    writer = DiagnosticReportWriter(tmp_path)
    artifacts = writer.write(_analysis(), episodes=(_episode(),))

    with pytest.raises(DiagnosticReportError) as invalid:
        writer.read("../escape")
    assert invalid.value.code == "DIAGNOSTIC_INVALID_ID"

    artifacts.latest_path.write_text("{bad", encoding="utf-8")
    with pytest.raises(DiagnosticReportError) as corrupt:
        writer.read("latest")
    assert corrupt.value.code == "DIAGNOSTIC_NOT_FOUND"

    artifacts.latest_path.write_text(
        json.dumps({"diagnostic_id": artifacts.json_path.stem}),
        encoding="utf-8",
    )
    payload = json.loads(artifacts.json_path.read_text(encoding="utf-8"))
    payload["schema_version"] = "wrong"
    artifacts.json_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(DiagnosticReportError) as schema:
        writer.read("latest")
    assert schema.value.code == "DIAGNOSTIC_INVALID_ARTIFACT"


def test_report_errors_are_redacted_and_do_not_publish_latest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = DiagnosticReportWriter(tmp_path)

    def fail(*args: object, **kwargs: object) -> str:
        raise RuntimeError(
            "https://host/path?token=secret&api_key=sendkey"
        )

    monkeypatch.setattr(writer, "_serialize", fail)
    with pytest.raises(DiagnosticReportError) as captured:
        writer.write(_analysis(), episodes=(_episode(),))

    public = json.dumps(captured.value.to_public_dict(), sort_keys=True)
    lowered = (str(captured.value) + public).lower()
    assert captured.value.code == "DIAGNOSTIC_SERIALIZATION_FAILED"
    for forbidden in (
        "sendkey",
        "token",
        "secret",
        "api_key",
        "http://",
        "https://",
    ):
        assert forbidden not in lowered
    assert not writer.latest_path.exists()


def test_oversized_serialization_fails_before_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = DiagnosticReportWriter(tmp_path)
    monkeypatch.setattr(
        writer,
        "_serialize",
        lambda payload: "x" * (10 * 1024 * 1024),
    )

    with pytest.raises(DiagnosticReportError) as captured:
        writer.write(_analysis(), episodes=(_episode(),))

    assert captured.value.code == "DIAGNOSTIC_SERIALIZATION_FAILED"
    assert not writer.latest_path.exists()


def test_write_failure_preserves_latest_and_removes_temporary_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = DiagnosticReportWriter(tmp_path)
    original = writer.write(_analysis(), episodes=(_episode(),))
    latest_before = original.latest_path.read_bytes()
    files_before = set(writer.diagnostics_dir.iterdir())
    original_write = diagnostic_report._write_temporary
    calls = 0

    def fail_second(path: Path, content: str | bytes) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("https://host/path?token=secret")
        original_write(path, content)

    monkeypatch.setattr(
        diagnostic_report,
        "_write_temporary",
        fail_second,
    )
    changed = replace(
        _analysis(),
        parity=replace(
            _analysis().parity,
            analytical_hash="f" * 64,
        ),
    )

    with pytest.raises(DiagnosticReportError) as captured:
        writer.write(changed, episodes=(_episode(),))

    assert captured.value.code == "DIAGNOSTIC_WRITE_FAILED"
    assert original.latest_path.read_bytes() == latest_before
    assert set(writer.diagnostics_dir.iterdir()) == files_before


def test_partial_temporary_write_is_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = DiagnosticReportWriter(tmp_path)

    def create_then_fail(path: Path, content: str | bytes) -> None:
        path.write_bytes(b"partial")
        raise OSError("write failed after create")

    monkeypatch.setattr(
        diagnostic_report,
        "_write_temporary",
        create_then_fail,
    )

    with pytest.raises(DiagnosticReportError) as captured:
        writer.write(_analysis(), episodes=(_episode(),))

    assert captured.value.code == "DIAGNOSTIC_WRITE_FAILED"
    assert not tuple(writer.diagnostics_dir.iterdir())


def test_large_fill_evidence_is_lossless_and_below_report_limit(
    tmp_path: Path,
) -> None:
    repeated = (_diagnostic_fill(),) * 20_000
    episode = replace(
        _episode(),
        fills=repeated,
        fill_count=len(repeated),
    )
    writer = DiagnosticReportWriter(tmp_path)

    artifacts = writer.write(_analysis(), episodes=(episode,))
    payload = json.loads(
        artifacts.json_path.read_text(encoding="utf-8")
    )
    decoded = decode_episode_evidence(payload)

    assert artifacts.json_path.stat().st_size < 10 * 1024 * 1024
    assert payload["episode_evidence"]["encoding"] == (
        "zlib-base64-canonical-json-v1"
    )
    assert len(decoded) == 1
    assert len(decoded[0]["fills"]) == 20_000
    assert decoded[0]["fills"][0] == decoded[0]["fills"][-1]


def test_episode_decimal_encoding_is_exact_and_compact(
    tmp_path: Path,
) -> None:
    tiny = Decimal("1E-3685")
    diagnostic = _diagnostic_fill()
    compact_fill = replace(
        diagnostic.fill,
        target_pct=tiny,
        quantity=tiny,
        executed_notional=tiny,
        fee=tiny,
        slippage_cost=tiny,
    )
    episode = replace(
        _episode(),
        fills=(replace(diagnostic, fill=compact_fill),),
    )
    writer = DiagnosticReportWriter(tmp_path)

    artifacts = writer.write(_analysis(), episodes=(episode,))
    payload = json.loads(
        artifacts.json_path.read_text(encoding="utf-8")
    )
    decoded = decode_episode_evidence(payload)
    encoded_target = decoded[0]["fills"][0]["fill"]["target_pct"]

    assert encoded_target == "1E-3685"
    assert Decimal(encoded_target) == tiny
    assert payload["episode_evidence"]["uncompressed_bytes"] < 100_000


def test_large_episode_evidence_uses_deterministic_verified_chunks(
    tmp_path: Path,
) -> None:
    repeated = (_diagnostic_fill(),) * 200
    episode = replace(
        _episode(),
        fills=repeated,
        fill_count=len(repeated),
    )
    writer = DiagnosticReportWriter(
        tmp_path,
        inline_episode_bytes=1,
    )

    first = writer.write(_analysis(), episodes=(episode,))
    payload = json.loads(
        first.json_path.read_text(encoding="utf-8")
    )
    first_chunks = {
        path.name: path.read_bytes()
        for path in first.episode_paths
    }
    second = writer.write(_analysis(), episodes=(episode,))

    assert payload["episode_evidence"]["encoding"] == (
        "zlib-file-chunks-canonical-json-v1"
    )
    assert first.episode_paths
    assert all(
        path.stat().st_size < 10 * 1024 * 1024
        for path in first.episode_paths
    )
    assert {
        path.name: path.read_bytes()
        for path in second.episode_paths
    } == first_chunks
    decoded = decode_episode_evidence(
        payload,
        artifact_path=first.json_path,
    )
    assert len(decoded[0]["fills"]) == 200

    first.episode_paths[0].write_bytes(b"corrupt")
    with pytest.raises(DiagnosticReportError) as captured:
        decode_episode_evidence(
            payload,
            artifact_path=first.json_path,
        )
    assert captured.value.code == "DIAGNOSTIC_INVALID_ARTIFACT"

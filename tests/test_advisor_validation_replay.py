from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from crypto_quant.advisor.config import load_agent_config
from crypto_quant.advisor.decision_core import AdvisorDecisionCore
from crypto_quant.advisor_validation.contracts import COST_SCENARIOS, ValidationVerdict
from crypto_quant.advisor_validation.diagnostic_trace import ReplayTraceCollector
from crypto_quant.advisor_validation.errors import DataFailureCode, ValidationError
from crypto_quant.advisor_validation.history_data import (
    BINANCE_MAINTENANCE_EXCLUSIONS,
    DatasetCandidate,
    DatasetManifest,
    DatasetStore,
    HistoricalDataset,
)
from crypto_quant.advisor_validation.replay import ValidationReplay
from crypto_quant.data.models import KlineData


UTC = timezone.utc


def _dataset(
    tmp_path: Path,
    *,
    start: datetime = datetime(2023, 11, 1, tzinfo=UTC),
    cutoff: datetime = datetime(2025, 1, 1, tzinfo=UTC),
    source: str = "TEST_FIXTURE",
    exclusions: tuple[datetime, ...] = (),
):
    hours = int((cutoff - start).total_seconds() // 3600)
    bars_by_symbol: dict[str, tuple[KlineData, ...]] = {}
    for symbol, initial, drift, amplitude in (
        ("BTC/USDT", Decimal("30000"), Decimal("1.25"), Decimal("1.25")),
        ("ETH/USDT", Decimal("1800"), Decimal("-0.04"), Decimal("0.08")),
    ):
        rows: list[KlineData] = []
        for index in range(hours):
            # Smooth trend plus a deterministic daily wave creates non-zero
            # volatility without relying on randomness or future values.
            wave = Decimal((index % 24) - 12) * amplitude / Decimal("8")
            if symbol == "ETH/USDT":
                wave += Decimal((((index // 24) * 7) % 17) - 8) * Decimal("2")
            open_price = initial + Decimal(index) * drift + wave
            close = open_price + drift / Decimal("2")
            rows.append(
                KlineData(
                    timestamp=start + timedelta(hours=index),
                    symbol=symbol,
                    exchange=source,
                    interval="1h",
                    open=open_price,
                    high=max(open_price, close) + amplitude,
                    low=min(open_price, close) - amplitude,
                    close=close,
                    volume=Decimal("100"),
                    bid_ask_spread=Decimal("0.0005"),
                )
            )
        bars_by_symbol[symbol] = tuple(
            row for row in rows if row.timestamp not in exclusions
        )
    return DatasetStore(tmp_path / "datasets").promote(
        DatasetCandidate(
            source=source,
            retrieved_at=cutoff,
            scored_start=start,
            cutoff=cutoff,
            bars_by_symbol=bars_by_symbol,
            maintenance_exclusions=exclusions,
        )
    )


def test_replay_is_deterministic_and_uses_shared_decision_core(
    tmp_path: Path,
    monkeypatch,
) -> None:
    dataset = _dataset(tmp_path)
    config = load_agent_config("config/agent.yaml")
    original = AdvisorDecisionCore.generate_with_diagnostics
    calls = 0
    targets_seen: list[dict[str, Decimal]] = []
    diagnostics: list[object] = []

    def spy(self, **kwargs):
        nonlocal calls
        calls += 1
        result = original(self, **kwargs)
        advice = result.advice
        targets_seen.append(
            {symbol: item.target_position_pct for symbol, item in advice.symbol_advices.items()}
        )
        diagnostics.append(
            (
                kwargs["correlation"],
                {
                    symbol: (state.state.value, state.confidence)
                    for symbol, state in kwargs["market_states"].states.items()
                },
                {symbol: item.reason for symbol, item in advice.symbol_advices.items()},
            )
        )
        return result

    monkeypatch.setattr(AdvisorDecisionCore, "generate_with_diagnostics", spy)
    first = ValidationReplay(config, dataset).run()
    second = ValidationReplay(config, dataset).run()

    assert first.to_canonical_json() == second.to_canonical_json()
    assert first.rule_version == "advisor-v1.1"
    assert first.dataset_id == dataset.manifest.dataset_id
    assert set(first.scenarios) == {item.name for item in COST_SCENARIOS}
    assert first.continuous["base"].advice_count > 0
    assert any(any(target > 0 for target in row.values()) for row in targets_seen), diagnostics[:3]
    assert first.continuous["base"].fills
    assert first.continuous["base"].fills[0].eligible_fill_time == (
        first.continuous["base"].fills[0].decision_time + timedelta(hours=1)
    )
    assert [window.label for window in first.windows if window.eligible] == [
        "2024-H1",
        "2024-H2",
    ]
    assert calls > 0


def test_optional_trace_collection_does_not_change_canonical_replay(
    tmp_path: Path,
) -> None:
    dataset = _dataset(tmp_path)
    config = load_agent_config("config/agent.yaml")
    baseline = ValidationReplay(config, dataset).run()
    collector = ReplayTraceCollector()

    traced = ValidationReplay(
        config,
        dataset,
        trace_collector=collector,
    ).run()

    assert traced.to_canonical_json() == baseline.to_canonical_json()
    assert collector.records
    assert {item.symbol for item in collector.records} == {
        "BTC/USDT",
        "ETH/USDT",
    }
    assert all(item.reason for item in collector.records)
    assert all(item.replay_label for item in collector.records)


def test_replay_module_does_not_rebuild_decision_policy() -> None:
    source = Path("crypto_quant/advisor_validation/replay.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    constructed = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "SignalFusionEngine" not in constructed
    assert "RiskPolicy" not in constructed


def test_partition_integrity_failure_produces_invalid_data(tmp_path: Path) -> None:
    dataset = _dataset(tmp_path)
    partition = dataset.root / dataset.manifest.partitions[0].path
    partition.write_text("corrupted\n", encoding="utf-8")

    result = ValidationReplay(load_agent_config("config/agent.yaml"), dataset).run()

    assert result.verdict is ValidationVerdict.INVALID_DATA
    assert result.integrity_failures == ("DATA_HASH_MISMATCH",)


@pytest.mark.parametrize(
    "code",
    (
        DataFailureCode.MISSING_BAR,
        DataFailureCode.HASH_MISMATCH,
        DataFailureCode.FUTURE_ACCESS,
        DataFailureCode.MALFORMED_ROW,
        DataFailureCode.INVALID_OHLCV,
    ),
)
def test_replay_propagates_integrity_and_causality_failures(
    tmp_path: Path,
    monkeypatch,
    code: DataFailureCode,
) -> None:
    manifest = DatasetManifest(
        schema_version="advisor-validation-dataset-v1",
        dataset_id="a" * 64,
        source="TEST_FIXTURE",
        retrieved_at=datetime(2025, 1, 1, tzinfo=UTC),
        scored_start=datetime(2024, 1, 1, tzinfo=UTC),
        cutoff=datetime(2025, 1, 1, tzinfo=UTC),
        partitions=(),
    )
    dataset = HistoricalDataset(tmp_path / manifest.dataset_id, manifest)

    def fail_resolve(self, reference):
        raise ValidationError(code)

    monkeypatch.setattr(DatasetStore, "resolve", fail_resolve)

    result = ValidationReplay(load_agent_config("config/agent.yaml"), dataset).run()

    assert result.verdict is ValidationVerdict.INVALID_DATA
    assert result.integrity_failures == (code.value,)


def test_incomplete_edge_window_is_excluded_without_invalidating_data(
    tmp_path: Path,
) -> None:
    dataset = _dataset(
        tmp_path,
        start=datetime(2024, 1, 1, tzinfo=UTC),
        cutoff=datetime(2024, 3, 15, tzinfo=UTC),
    )

    result = ValidationReplay(load_agent_config("config/agent.yaml"), dataset).run()

    assert result.verdict is ValidationVerdict.FAIL
    assert result.integrity_failures == ()
    assert len(result.windows) == 1
    assert result.windows[0].reason_code == "incomplete_coverage"
    assert result.windows[0].replay is None


def test_replay_pauses_for_approved_maintenance_and_resumes_after_warmup(
    tmp_path: Path,
) -> None:
    start = datetime(2019, 1, 1, tzinfo=UTC)
    cutoff = datetime(2019, 8, 1, tzinfo=UTC)
    exclusions = tuple(
        instant
        for instant in BINANCE_MAINTENANCE_EXCLUSIONS
        if start <= instant < cutoff
    )
    dataset = _dataset(
        tmp_path,
        start=start,
        cutoff=cutoff,
        source="BINANCE_DATA",
        exclusions=exclusions,
    )

    result = ValidationReplay(load_agent_config("config/agent.yaml"), dataset).run()

    assert result.verdict is not ValidationVerdict.INVALID_DATA
    assert result.maintenance_exclusions == tuple(
        instant.isoformat() for instant in exclusions
    )
    assert result.continuous["base"].advice_count > 0
    assert result.continuous["base"].audit.skipped_fill_count >= 0


def test_half_year_is_ineligible_until_maintenance_warmup_recovers(
    tmp_path: Path,
) -> None:
    start = datetime(2019, 6, 1, tzinfo=UTC)
    cutoff = datetime(2020, 7, 1, tzinfo=UTC)
    exclusions = tuple(
        instant
        for instant in BINANCE_MAINTENANCE_EXCLUSIONS
        if start <= instant < cutoff
    )
    dataset = _dataset(
        tmp_path,
        start=start,
        cutoff=cutoff,
        source="BINANCE_DATA",
        exclusions=exclusions,
    )

    result = ValidationReplay(load_agent_config("config/agent.yaml"), dataset).run()
    window = next(item for item in result.windows if item.label == "2020-H1")

    assert window.eligible is False
    assert window.reason_code == "maintenance_warmup"
    assert window.replay is None

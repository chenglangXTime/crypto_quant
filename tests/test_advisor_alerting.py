from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from crypto_quant.advisor.alerting import (
    AlertState,
    AlertStateError,
    AlertStateStore,
    detect_alerts,
    filter_due_alerts,
    snapshot_from_brief,
)


NOW = datetime(2026, 7, 14, tzinfo=timezone.utc)


def _brief(
    *,
    action: str = "观望",
    symbol_risk: str = "low",
    overall_risk: str = "低风险",
    quality: str = "good",
    market_state: str = "震荡整理",
    circuit: str = "正常",
    cooldown: str = "未激活",
    trigger: str = "等待高周期确认",
    run_id: str = "run-1",
    portfolio_status: str = "available",
    portfolio_issues: tuple[str, ...] = (),
    crypto_ratio: Decimal = Decimal("0.50"),
    total_crypto_limit_exceeded: bool = False,
    strategy_limit_symbols: tuple[str, ...] = (),
) -> SimpleNamespace:
    return SimpleNamespace(
        analysis_run_id=run_id,
        rule_version="advisor-v1",
        timestamp=NOW,
        symbol_sections=[
            SimpleNamespace(
                symbol="BTC/USDT",
                advice_action=action,
                risk_level=symbol_risk,
                data_quality=quality,
                market_state=market_state,
                trigger=trigger,
            )
        ],
        risk_section=SimpleNamespace(
            overall_risk_level=overall_risk,
            circuit_breaker_status=circuit,
            cooldown_status=cooldown,
        ),
        portfolio_section=SimpleNamespace(
            valuation_status=portfolio_status,
            portfolio_issue_symbols=portfolio_issues,
            crypto_ratio=crypto_ratio,
            total_crypto_limit_exceeded=total_crypto_limit_exceeded,
            strategy_limit_symbols=strategy_limit_symbols,
        ),
    )


def test_first_snapshot_establishes_baseline_without_alerts() -> None:
    current = snapshot_from_brief(_brief())

    assert detect_alerts(None, current) == []


@pytest.mark.parametrize(
    ("before", "after", "kind"),
    [
        ({}, {"action": "减仓"}, "action_change"),
        ({}, {"overall_risk": "高风险"}, "risk_increase"),
        ({}, {"quality": "stale"}, "data_quality_degraded"),
        ({}, {"market_state": "下降趋势"}, "market_state_change"),
        ({}, {"circuit": "日回撤熔断激活"}, "circuit_breaker_activated"),
        ({}, {"cooldown": "已激活"}, "cooldown_activated"),
    ],
)
def test_detects_material_alert_changes(
    before: dict[str, str],
    after: dict[str, str],
    kind: str,
) -> None:
    previous = snapshot_from_brief(_brief(**before))
    current = snapshot_from_brief(_brief(run_id="run-2", **after))

    events = detect_alerts(previous, current)

    assert kind in {event.kind for event in events}
    assert all(event.rule_version == "advisor-v1" for event in events)
    assert all(event.analysis_run_id == "run-2" for event in events)


def test_risk_and_data_quality_improvements_do_not_alert() -> None:
    previous = snapshot_from_brief(
        _brief(overall_risk="高风险", quality="conflicted")
    )
    current = snapshot_from_brief(
        _brief(run_id="run-2", overall_risk="低风险", quality="good")
    )

    kinds = {event.kind for event in detect_alerts(previous, current)}

    assert "risk_increase" not in kinds
    assert "data_quality_degraded" not in kinds


def test_filter_due_alerts_suppresses_same_key_inside_cooldown() -> None:
    previous = snapshot_from_brief(_brief())
    current = snapshot_from_brief(_brief(run_id="run-2", action="减仓"))
    events = detect_alerts(previous, current)
    sent_at = {events[0].event_key: NOW - timedelta(hours=2)}

    assert filter_due_alerts(events, sent_at, now=NOW, cooldown_hours=24) == []
    assert filter_due_alerts(events, sent_at, now=NOW, cooldown_hours=1) == events


def test_event_key_is_isolated_by_rule_version() -> None:
    previous = snapshot_from_brief(_brief())
    changed = _brief(run_id="run-2", action="减仓")
    changed.rule_version = "advisor-v2"
    current = snapshot_from_brief(changed)

    event = detect_alerts(previous, current)[0]

    assert "advisor-v2" in event.event_key


def test_action_event_key_distinguishes_deterministic_trigger_reason() -> None:
    previous = snapshot_from_brief(_brief())
    drawdown = snapshot_from_brief(
        _brief(run_id="run-2", action="减仓", trigger="日回撤熔断")
    )
    trend = snapshot_from_brief(
        _brief(run_id="run-3", action="减仓", trigger="高周期下降趋势")
    )

    drawdown_event = detect_alerts(previous, drawdown)[0]
    trend_event = detect_alerts(previous, trend)[0]

    assert drawdown_event.reason_code != trend_event.reason_code
    assert drawdown_event.event_key != trend_event.event_key


def test_alert_state_store_round_trips_atomically(tmp_path: Path) -> None:
    path = tmp_path / "alerts.json"
    snapshot = snapshot_from_brief(_brief())
    state = AlertState(snapshot=snapshot, sent_at={"event-1": NOW})

    AlertStateStore(path).save(state)
    loaded = AlertStateStore(path).load()

    assert loaded == state
    assert not path.with_suffix(".json.tmp").exists()


def test_alert_state_store_refuses_corrupted_state_without_overwrite(
    tmp_path: Path,
) -> None:
    path = tmp_path / "alerts.json"
    path.write_text("not-json", encoding="utf-8")
    store = AlertStateStore(path)

    with pytest.raises(AlertStateError, match="corrupt"):
        store.load()

    assert path.read_text(encoding="utf-8") == "not-json"


def test_portfolio_quote_degradation_alerts_without_alt_action_event() -> None:
    previous = snapshot_from_brief(_brief())
    current = snapshot_from_brief(
        _brief(
            run_id="run-2",
            portfolio_status="unavailable",
            portfolio_issues=("HYPE/USDT",),
        )
    )

    events = detect_alerts(previous, current)

    assert [event.kind for event in events] == ["portfolio_data_degraded"]
    assert events[0].symbol is None
    assert all(event.kind != "action_change" for event in events)


def test_portfolio_limit_crossing_alerts_only_on_worsening() -> None:
    previous = snapshot_from_brief(
        _brief(crypto_ratio=Decimal("0.59"), total_crypto_limit_exceeded=False)
    )
    current = snapshot_from_brief(
        _brief(
            run_id="run-2",
            crypto_ratio=Decimal("0.61"),
            total_crypto_limit_exceeded=True,
        )
    )

    assert [event.kind for event in detect_alerts(previous, current)] == [
        "total_crypto_limit_crossed"
    ]
    assert detect_alerts(current, previous) == []


def test_strategy_limit_crossing_uses_portfolio_precomputed_symbols() -> None:
    previous = snapshot_from_brief(_brief())
    current = snapshot_from_brief(
        _brief(run_id="run-2", strategy_limit_symbols=("BTC/USDT",))
    )

    events = detect_alerts(previous, current)

    assert [event.kind for event in events] == ["strategy_limit_crossed"]
    assert events[0].symbol == "BTC/USDT"


def test_alert_state_version_two_loads_legacy_version_one(tmp_path: Path) -> None:
    path = tmp_path / "alerts.json"
    snapshot = snapshot_from_brief(_brief())
    AlertStateStore(path).save(AlertState(snapshot=snapshot, sent_at={}))
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["version"] = 1
    for field in (
        "portfolio_valuation_status",
        "portfolio_issue_symbols",
        "total_crypto_limit_exceeded",
        "strategy_limit_symbols",
    ):
        payload["snapshot"].pop(field)
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = AlertStateStore(path).load()

    assert loaded is not None
    assert loaded.snapshot.portfolio_valuation_status == "available"
    assert loaded.snapshot.portfolio_issue_symbols == ()


@pytest.mark.parametrize("mutation", ["root_list", "string_bool", "missing_v2_field"])
def test_alert_state_rejects_malformed_version_two_without_overwrite(
    tmp_path: Path,
    mutation: str,
) -> None:
    path = tmp_path / "alerts.json"
    AlertStateStore(path).save(
        AlertState(snapshot=snapshot_from_brief(_brief()), sent_at={})
    )
    payload: object = json.loads(path.read_text(encoding="utf-8"))
    if mutation == "root_list":
        payload = []
    else:
        assert isinstance(payload, dict)
        snapshot = payload["snapshot"]
        assert isinstance(snapshot, dict)
        if mutation == "string_bool":
            snapshot["total_crypto_limit_exceeded"] = "false"
        else:
            snapshot.pop("portfolio_valuation_status")
    original = json.dumps(payload)
    path.write_text(original, encoding="utf-8")

    with pytest.raises(AlertStateError, match="corrupt"):
        AlertStateStore(path).load()

    assert path.read_text(encoding="utf-8") == original

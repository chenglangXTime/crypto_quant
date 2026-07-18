import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from crypto_quant.advisor.alerting import (
    AlertState,
    AlertStateStore,
    detect_alerts,
    snapshot_from_brief,
)
from crypto_quant.advisor.audit import AuditWriter
from crypto_quant.advisor.notification import NotificationResult
from crypto_quant.advisor.scheduled_runner import (
    ScheduledAdvisorRunner,
    event_check_hours,
)


NOW = datetime(2026, 7, 14, tzinfo=timezone.utc)


def _brief(
    *,
    run_id: str,
    action: str = "观望",
    portfolio_status: str = "available",
    portfolio_issues: tuple[str, ...] = (),
) -> SimpleNamespace:
    return SimpleNamespace(
        analysis_run_id=run_id,
        rule_version="advisor-v1",
        timestamp=NOW,
        title="每日简报",
        symbol_sections=[
            SimpleNamespace(
                symbol="BTC/USDT",
                advice_action=action,
                risk_level="low",
                data_quality="good",
                market_state="震荡整理",
                trigger="等待高周期确认",
            )
        ],
        risk_section=SimpleNamespace(
            overall_risk_level="低风险",
            circuit_breaker_status="正常",
            cooldown_status="未激活",
        ),
        portfolio_section=SimpleNamespace(
            valuation_status=portfolio_status,
            portfolio_issue_symbols=portfolio_issues,
            total_crypto_limit_exceeded=False,
            strategy_limit_symbols=(),
        ),
    )


class FakeAgent:
    def __init__(self, brief: SimpleNamespace) -> None:
        self.brief = brief
        self.calls = 0
        self.brief_generator = SimpleNamespace(
            render_markdown=lambda value: f"brief:{value.analysis_run_id}"
        )

    async def run_daily_cycle(self, now: datetime) -> SimpleNamespace:
        assert now is NOW
        self.calls += 1
        return self.brief


class FakeSink:
    def __init__(self, result: NotificationResult) -> None:
        self.result = result
        self.messages: list[object] = []

    def send(self, message: object) -> NotificationResult:
        self.messages.append(message)
        return self.result


def _runner(
    tmp_path: Path,
    agent: FakeAgent,
    sink: FakeSink,
) -> ScheduledAdvisorRunner:
    return ScheduledAdvisorRunner(
        agent=agent,
        sink=sink,
        state_store=AlertStateStore(tmp_path / "alert-state.json"),
        notification_audit=AuditWriter(tmp_path / "notification-audit.jsonl"),
        cooldown_hours=24,
        id_factory=lambda: "notification-1",
    )


@pytest.mark.asyncio
async def test_first_daily_run_uses_one_brief_and_establishes_baseline(
    tmp_path: Path,
) -> None:
    agent = FakeAgent(_brief(run_id="run-1"))
    sink = FakeSink(NotificationResult(channel="serverchan", status="sent"))
    runner = _runner(tmp_path, agent, sink)

    result = await runner.run("daily", now=NOW)

    assert agent.calls == 1
    assert len(sink.messages) == 1
    assert result.alert_count == 0
    assert runner.state_store.load().snapshot.analysis_run_id == "run-1"


@pytest.mark.asyncio
async def test_daily_run_combines_due_alerts_into_same_notification(
    tmp_path: Path,
) -> None:
    state_store = AlertStateStore(tmp_path / "alert-state.json")
    state_store.save(
        AlertState(snapshot=snapshot_from_brief(_brief(run_id="run-1")), sent_at={})
    )
    agent = FakeAgent(_brief(run_id="run-2", action="减仓"))
    sink = FakeSink(NotificationResult(channel="serverchan", status="sent"))
    runner = _runner(tmp_path, agent, sink)

    result = await runner.run("daily", now=NOW)

    assert agent.calls == 1
    assert len(sink.messages) == 1
    assert result.alert_count == 1
    assert "action_change" in sink.messages[0].body
    assert "等待高周期确认" in sink.messages[0].body
    saved = state_store.load()
    assert saved.snapshot.analysis_run_id == "run-2"
    assert len(saved.sent_at) == 1


@pytest.mark.asyncio
async def test_failed_event_delivery_keeps_previous_snapshot_for_retry(
    tmp_path: Path,
) -> None:
    state_store = AlertStateStore(tmp_path / "alert-state.json")
    state_store.save(
        AlertState(snapshot=snapshot_from_brief(_brief(run_id="run-1")), sent_at={})
    )
    agent = FakeAgent(_brief(run_id="run-2", action="减仓"))
    sink = FakeSink(
        NotificationResult(
            channel="serverchan",
            status="failed",
            error_code="transport_error",
        )
    )
    runner = _runner(tmp_path, agent, sink)

    await runner.run("event", now=NOW)

    assert state_store.load().snapshot.analysis_run_id == "run-1"


@pytest.mark.asyncio
async def test_event_run_without_changes_does_not_send(tmp_path: Path) -> None:
    state_store = AlertStateStore(tmp_path / "alert-state.json")
    state_store.save(
        AlertState(snapshot=snapshot_from_brief(_brief(run_id="run-1")), sent_at={})
    )
    agent = FakeAgent(_brief(run_id="run-2"))
    sink = FakeSink(NotificationResult(channel="serverchan", status="sent"))
    runner = _runner(tmp_path, agent, sink)

    result = await runner.run("event", now=NOW)

    assert result.notification_result is None
    assert sink.messages == []
    assert state_store.load().snapshot.analysis_run_id == "run-2"


@pytest.mark.asyncio
async def test_notification_audit_contains_metadata_but_not_payload(
    tmp_path: Path,
) -> None:
    agent = FakeAgent(_brief(run_id="run-1"))
    sink = FakeSink(
        NotificationResult(
            channel="serverchan",
            status="failed",
            error_code="transport_error",
        )
    )
    runner = _runner(tmp_path, agent, sink)

    await runner.run("daily", now=NOW)

    row = json.loads(
        (tmp_path / "notification-audit.jsonl").read_text(encoding="utf-8")
    )
    assert row == {
        "analysis_run_id": "run-1",
        "as_of": NOW.isoformat(),
        "channel": "serverchan",
        "error_code": "transport_error",
        "event_keys": [],
        "event_type": "notification_attempt",
        "notification_id": "notification-1",
        "rule_version": "advisor-v1",
        "status": "failed",
    }
    assert "body" not in row
    assert "title" not in row


def test_event_check_hours_exclude_daily_hour_to_avoid_duplicate_batch() -> None:
    assert event_check_hours(interval_hours=4, daily_hour=8) == (0, 4, 12, 16, 20)


@pytest.mark.asyncio
async def test_portfolio_degradation_event_is_deduplicated_and_audit_is_safe(
    tmp_path: Path,
) -> None:
    state_store = AlertStateStore(tmp_path / "alert-state.json")
    prior = snapshot_from_brief(_brief(run_id="run-1"))
    degraded = snapshot_from_brief(
        _brief(
            run_id="run-preview",
            portfolio_status="unavailable",
            portfolio_issues=("HYPE/USDT",),
        )
    )
    event = detect_alerts(prior, degraded)[0]
    state_store.save(AlertState(snapshot=prior, sent_at={event.event_key: NOW}))
    agent = FakeAgent(
        _brief(
            run_id="run-2",
            portfolio_status="unavailable",
            portfolio_issues=("HYPE/USDT",),
        )
    )
    sink = FakeSink(NotificationResult(channel="serverchan", status="sent"))
    runner = _runner(tmp_path, agent, sink)

    result = await runner.run("event", now=NOW)

    assert result.alert_count == 0
    assert sink.messages == []
    audit_path = tmp_path / "notification-audit.jsonl"
    assert not audit_path.exists()

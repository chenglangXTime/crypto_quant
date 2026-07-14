"""One-shot scheduled analysis and notification orchestration."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable
from uuid import uuid4

from crypto_quant.advisor.alerting import (
    AlertEvent,
    AlertState,
    AlertStateStore,
    detect_alerts,
    filter_due_alerts,
    snapshot_from_brief,
)
from crypto_quant.advisor.audit import AuditWriter
from crypto_quant.advisor.notification import (
    NotificationMessage,
    NotificationResult,
    NotificationSink,
)


@dataclass(frozen=True, slots=True)
class ScheduledRunResult:
    mode: str
    analysis_run_id: str
    alert_count: int
    notification_result: NotificationResult | None


def event_check_hours(*, interval_hours: int, daily_hour: int) -> tuple[int, ...]:
    """Return event hours with the daily hour removed to avoid duplicate analysis."""
    return tuple(hour for hour in range(0, 24, interval_hours) if hour != daily_hour)


def _render_events(events: list[AlertEvent]) -> str:
    lines = ["## 重要变化"]
    for event in events:
        scope = event.symbol or "组合"
        lines.append(
            f"- {scope} `{event.kind}`：{event.old_value} → {event.new_value}；"
            f"原因：{event.reason}"
        )
    return "\n".join(lines)


class ScheduledAdvisorRunner:
    """Generate one brief and optionally deliver one combined notification."""

    def __init__(
        self,
        *,
        agent: Any,
        sink: NotificationSink,
        state_store: AlertStateStore,
        notification_audit: AuditWriter,
        cooldown_hours: int,
        id_factory: Callable[[], str] = lambda: uuid4().hex,
    ) -> None:
        self.agent = agent
        self.sink = sink
        self.state_store = state_store
        self.notification_audit = notification_audit
        self.cooldown_hours = cooldown_hours
        self.id_factory = id_factory

    async def run(self, mode: str, *, now: datetime) -> ScheduledRunResult:
        if mode not in {"daily", "event"}:
            raise ValueError("scheduled mode must be daily or event")
        prior_state = self.state_store.load()
        brief = await self.agent.run_daily_cycle(now=now)
        current = snapshot_from_brief(brief)
        events = detect_alerts(
            prior_state.snapshot if prior_state is not None else None,
            current,
        )
        sent_at = dict(prior_state.sent_at) if prior_state is not None else {}
        due = filter_due_alerts(
            events,
            sent_at,
            now=now,
            cooldown_hours=self.cooldown_hours,
        )

        notification_result: NotificationResult | None = None
        notification_id: str | None = None
        if mode == "daily" or due:
            notification_id = self.id_factory()
            if mode == "daily":
                body = self.agent.brief_generator.render_markdown(brief)
                if due:
                    body += "\n\n" + _render_events(due)
                title = brief.title
                event_key = f"daily|{brief.timestamp.date()}|{brief.rule_version}"
            else:
                body = _render_events(due)
                title = "Crypto Advisor 变化提醒"
                event_key = due[0].event_key
            message = NotificationMessage(
                notification_id=notification_id,
                analysis_run_id=brief.analysis_run_id,
                rule_version=brief.rule_version,
                event_key=event_key,
                title=title,
                body=body,
                created_at=now,
            )
            notification_result = await asyncio.to_thread(self.sink.send, message)
            self.notification_audit.append(
                {
                    "event_type": "notification_attempt",
                    "notification_id": notification_id,
                    "analysis_run_id": brief.analysis_run_id,
                    "rule_version": brief.rule_version,
                    "as_of": now,
                    "event_keys": [event.event_key for event in due],
                    "channel": notification_result.channel,
                    "status": notification_result.status,
                    "error_code": notification_result.error_code,
                }
            )

        if prior_state is None or not due:
            self.state_store.save(AlertState(snapshot=current, sent_at=sent_at))
        elif notification_result is not None and notification_result.success:
            sent_at.update({event.event_key: now for event in due})
            self.state_store.save(AlertState(snapshot=current, sent_at=sent_at))

        return ScheduledRunResult(
            mode=mode,
            analysis_run_id=brief.analysis_run_id,
            alert_count=len(due),
            notification_result=notification_result,
        )

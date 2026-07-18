"""Deterministic alert change detection and deduplication state."""

from __future__ import annotations

import json
import os
from hashlib import sha256
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from crypto_quant.advisor.daily_brief import DailyBrief


RISK_RANK = {
    "low": 0,
    "低风险": 0,
    "moderate": 1,
    "中等风险": 1,
    "high": 2,
    "高风险": 2,
    "extreme": 3,
    "极高风险": 3,
}
QUALITY_RANK = {"good": 0, "stale": 1, "conflicted": 2, "insufficient": 3}


@dataclass(frozen=True, slots=True)
class SymbolAlertSnapshot:
    symbol: str
    action: str
    risk_level: str
    data_quality: str
    market_state: str
    trigger: str


@dataclass(frozen=True, slots=True)
class AlertSnapshot:
    analysis_run_id: str
    rule_version: str
    timestamp: datetime
    symbols: tuple[SymbolAlertSnapshot, ...]
    overall_risk_level: str
    circuit_breaker_status: str
    cooldown_status: str
    portfolio_valuation_status: str
    portfolio_issue_symbols: tuple[str, ...]
    total_crypto_limit_exceeded: bool
    strategy_limit_symbols: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AlertEvent:
    kind: str
    symbol: str | None
    old_value: str
    new_value: str
    reason_code: str
    reason: str
    analysis_run_id: str
    rule_version: str
    timestamp: datetime

    @property
    def event_key(self) -> str:
        scope = self.symbol or "portfolio"
        return "|".join(
            (scope, self.kind, self.new_value, self.reason_code, self.rule_version)
        )


@dataclass(frozen=True, slots=True)
class AlertState:
    snapshot: AlertSnapshot
    sent_at: dict[str, datetime]


class AlertStateError(RuntimeError):
    """Raised when persisted alert state cannot be trusted."""


def snapshot_from_brief(brief: DailyBrief) -> AlertSnapshot:
    """Extract only deterministic, alert-relevant fields from a brief."""
    symbols = tuple(
        sorted(
            (
                SymbolAlertSnapshot(
                    symbol=item.symbol,
                    action=item.advice_action,
                    risk_level=item.risk_level,
                    data_quality=item.data_quality,
                    market_state=item.market_state,
                    trigger=item.trigger,
                )
                for item in brief.symbol_sections
            ),
            key=lambda item: item.symbol,
        )
    )
    return AlertSnapshot(
        analysis_run_id=brief.analysis_run_id,
        rule_version=brief.rule_version,
        timestamp=brief.timestamp,
        symbols=symbols,
        overall_risk_level=brief.risk_section.overall_risk_level,
        circuit_breaker_status=brief.risk_section.circuit_breaker_status,
        cooldown_status=brief.risk_section.cooldown_status,
        portfolio_valuation_status=brief.portfolio_section.valuation_status,
        portfolio_issue_symbols=tuple(
            sorted(brief.portfolio_section.portfolio_issue_symbols)
        ),
        total_crypto_limit_exceeded=(
            brief.portfolio_section.total_crypto_limit_exceeded
        ),
        strategy_limit_symbols=tuple(
            sorted(brief.portfolio_section.strategy_limit_symbols)
        ),
    )


def _event(
    current: AlertSnapshot,
    *,
    kind: str,
    symbol: str | None,
    old_value: str,
    new_value: str,
    reason_code: str | None = None,
    reason: str | None = None,
) -> AlertEvent:
    return AlertEvent(
        kind=kind,
        symbol=symbol,
        old_value=old_value,
        new_value=new_value,
        reason_code=reason_code or kind,
        reason=reason or kind,
        analysis_run_id=current.analysis_run_id,
        rule_version=current.rule_version,
        timestamp=current.timestamp,
    )


def detect_alerts(
    previous: AlertSnapshot | None,
    current: AlertSnapshot,
) -> list[AlertEvent]:
    """Return material changes; a first observation only establishes a baseline."""
    if previous is None:
        return []
    events: list[AlertEvent] = []
    previous_symbols = {item.symbol: item for item in previous.symbols}
    for item in current.symbols:
        old = previous_symbols.get(item.symbol)
        if old is None:
            continue
        if old.action != item.action:
            trigger_code = sha256(item.trigger.encode("utf-8")).hexdigest()[:12]
            events.append(
                _event(
                    current,
                    kind="action_change",
                    symbol=item.symbol,
                    old_value=old.action,
                    new_value=item.action,
                    reason_code=f"action_change:{trigger_code}",
                    reason=item.trigger,
                )
            )
        if RISK_RANK.get(item.risk_level, 0) > RISK_RANK.get(old.risk_level, 0):
            events.append(
                _event(
                    current,
                    kind="risk_increase",
                    symbol=item.symbol,
                    old_value=old.risk_level,
                    new_value=item.risk_level,
                )
            )
        if QUALITY_RANK.get(item.data_quality, 0) > QUALITY_RANK.get(
            old.data_quality, 0
        ):
            events.append(
                _event(
                    current,
                    kind="data_quality_degraded",
                    symbol=item.symbol,
                    old_value=old.data_quality,
                    new_value=item.data_quality,
                )
            )
        if old.market_state != item.market_state:
            events.append(
                _event(
                    current,
                    kind="market_state_change",
                    symbol=item.symbol,
                    old_value=old.market_state,
                    new_value=item.market_state,
                )
            )
    if RISK_RANK.get(current.overall_risk_level, 0) > RISK_RANK.get(
        previous.overall_risk_level, 0
    ):
        events.append(
            _event(
                current,
                kind="risk_increase",
                symbol=None,
                old_value=previous.overall_risk_level,
                new_value=current.overall_risk_level,
            )
        )
    if (
        "熔断" not in previous.circuit_breaker_status
        and "熔断" in current.circuit_breaker_status
    ):
        events.append(
            _event(
                current,
                kind="circuit_breaker_activated",
                symbol=None,
                old_value=previous.circuit_breaker_status,
                new_value=current.circuit_breaker_status,
            )
        )
    if previous.cooldown_status != "已激活" and current.cooldown_status == "已激活":
        events.append(
            _event(
                current,
                kind="cooldown_activated",
                symbol=None,
                old_value=previous.cooldown_status,
                new_value=current.cooldown_status,
            )
        )
    if (
        previous.portfolio_valuation_status == "available"
        and current.portfolio_valuation_status != "available"
    ):
        issues = ",".join(current.portfolio_issue_symbols) or "portfolio"
        events.append(
            _event(
                current,
                kind="portfolio_data_degraded",
                symbol=None,
                old_value=previous.portfolio_valuation_status,
                new_value=current.portfolio_valuation_status,
                reason_code=f"portfolio_data_degraded:{issues}",
                reason=f"组合估值数据恶化：{issues}",
            )
        )
    if (
        not previous.total_crypto_limit_exceeded
        and current.total_crypto_limit_exceeded
    ):
        events.append(
            _event(
                current,
                kind="total_crypto_limit_crossed",
                symbol=None,
                old_value="within_limit",
                new_value="exceeded",
                reason="非 USDT 总仓位超过配置上限",
            )
        )
    newly_exceeded = sorted(
        set(current.strategy_limit_symbols) - set(previous.strategy_limit_symbols)
    )
    for symbol in newly_exceeded:
        events.append(
            _event(
                current,
                kind="strategy_limit_crossed",
                symbol=symbol,
                old_value="within_limit",
                new_value="exceeded",
                reason="策略币种仓位超过配置上限",
            )
        )
    return events


def filter_due_alerts(
    events: list[AlertEvent],
    sent_at: dict[str, datetime],
    *,
    now: datetime,
    cooldown_hours: int,
) -> list[AlertEvent]:
    cutoff = now - timedelta(hours=cooldown_hours)
    return [
        event
        for event in events
        if sent_at.get(event.event_key) is None or sent_at[event.event_key] <= cutoff
    ]


class AlertStateStore:
    """Persist alert state with atomic replacement and strict corruption handling."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> AlertState | None:
        if not self.path.exists():
            return None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise TypeError("alert state root must be an object")
            version = raw.get("version", 1)
            if version not in {1, 2}:
                raise ValueError("unsupported alert state version")
            snapshot_raw = raw["snapshot"]
            if not isinstance(snapshot_raw, dict):
                raise TypeError("alert snapshot must be an object")
            if version == 2:
                required = {
                    "portfolio_valuation_status",
                    "portfolio_issue_symbols",
                    "total_crypto_limit_exceeded",
                    "strategy_limit_symbols",
                }
                if not required <= snapshot_raw.keys():
                    raise KeyError("version-2 portfolio alert fields are required")
            portfolio_issues = snapshot_raw.get("portfolio_issue_symbols", [])
            strategy_limits = snapshot_raw.get("strategy_limit_symbols", [])
            total_limit = snapshot_raw.get("total_crypto_limit_exceeded", False)
            if (
                not isinstance(portfolio_issues, list)
                or not all(isinstance(item, str) for item in portfolio_issues)
                or not isinstance(strategy_limits, list)
                or not all(isinstance(item, str) for item in strategy_limits)
                or not isinstance(total_limit, bool)
            ):
                raise TypeError("portfolio alert fields are malformed")
            timestamp = datetime.fromisoformat(snapshot_raw["timestamp"])
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError("alert timestamp must be timezone-aware")
            snapshot = AlertSnapshot(
                analysis_run_id=str(snapshot_raw["analysis_run_id"]),
                rule_version=str(snapshot_raw["rule_version"]),
                timestamp=timestamp,
                symbols=tuple(
                    SymbolAlertSnapshot(**item) for item in snapshot_raw["symbols"]
                ),
                overall_risk_level=str(snapshot_raw["overall_risk_level"]),
                circuit_breaker_status=str(snapshot_raw["circuit_breaker_status"]),
                cooldown_status=str(snapshot_raw["cooldown_status"]),
                portfolio_valuation_status=str(
                    snapshot_raw.get("portfolio_valuation_status", "available")
                ),
                portfolio_issue_symbols=tuple(portfolio_issues),
                total_crypto_limit_exceeded=total_limit,
                strategy_limit_symbols=tuple(strategy_limits),
            )
            sent_at_raw = raw.get("sent_at", {})
            if not isinstance(sent_at_raw, dict):
                raise TypeError("alert sent_at must be an object")
            sent_at = {
                str(key): datetime.fromisoformat(value)
                for key, value in sent_at_raw.items()
            }
            return AlertState(snapshot=snapshot, sent_at=sent_at)
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise AlertStateError("alert state is corrupt; refusing to overwrite") from exc

    def save(self, state: AlertState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "version": 2,
            "snapshot": {
                **asdict(state.snapshot),
                "timestamp": state.snapshot.timestamp.isoformat(),
                "symbols": [asdict(item) for item in state.snapshot.symbols],
            },
            "sent_at": {
                key: value.isoformat() for key, value in sorted(state.sent_at.items())
            },
        }
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(temporary, self.path)

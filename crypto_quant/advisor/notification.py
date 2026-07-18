"""Safe notification interfaces for the read-only advisor."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
import urllib.parse
import urllib.request

from crypto_quant.advisor.config import NotificationConfig


MAX_RESPONSE_BYTES = 65_536


@dataclass(frozen=True, slots=True)
class NotificationMessage:
    notification_id: str
    analysis_run_id: str
    rule_version: str
    event_key: str
    title: str
    body: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class NotificationResult:
    channel: str
    status: str
    error_code: str | None = None

    @property
    def success(self) -> bool:
        return self.status == "sent"


class NotificationSink(Protocol):
    def send(self, message: NotificationMessage) -> NotificationResult: ...


class NullNotificationSink:
    """A deterministic sink used for disabled or unconfigured delivery."""

    def __init__(self, reason: str = "disabled") -> None:
        self.reason = reason

    def send(self, message: NotificationMessage) -> NotificationResult:
        del message
        return NotificationResult(
            channel="none",
            status="skipped",
            error_code=self.reason,
        )


def truncate_utf8(text: str, *, max_bytes: int, suffix: str = "\n\n…（已截断）") -> str:
    """Truncate text to a UTF-8 byte budget without splitting a code point."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix_bytes = suffix.encode("utf-8")
    if len(suffix_bytes) >= max_bytes:
        return suffix_bytes[:max_bytes].decode("utf-8", errors="ignore")
    prefix = encoded[: max_bytes - len(suffix_bytes)].decode(
        "utf-8", errors="ignore"
    )
    return prefix + suffix


class ServerChanNotificationSink:
    """ServerChan transport that never exposes its credential in results."""

    def __init__(
        self,
        sendkey: str,
        *,
        timeout_seconds: int = 10,
        max_payload_bytes: int = 4000,
        opener: Callable[..., Any] = urllib.request.urlopen,
    ) -> None:
        if not sendkey:
            raise ValueError("ServerChan credential is required")
        self._sendkey = sendkey
        self._timeout_seconds = timeout_seconds
        self._max_payload_bytes = max_payload_bytes
        self._opener = opener

    def send(self, message: NotificationMessage) -> NotificationResult:
        body = truncate_utf8(message.body, max_bytes=self._max_payload_bytes)
        payload = urllib.parse.urlencode(
            {"title": message.title, "desp": body}
        ).encode("utf-8")
        request = urllib.request.Request(
            f"https://sctapi.ftqq.com/{self._sendkey}.send",
            data=payload,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        raw: bytes | None = None
        for attempt in range(2):
            try:
                with self._opener(
                    request, timeout=self._timeout_seconds
                ) as response:
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
                break
            except Exception:
                if attempt == 1:
                    return NotificationResult(
                        channel="serverchan",
                        status="failed",
                        error_code="transport_error",
                    )
        if raw is None:
            return NotificationResult(
                channel="serverchan",
                status="failed",
                error_code="transport_error",
            )
        if len(raw) > MAX_RESPONSE_BYTES:
            return NotificationResult(
                channel="serverchan",
                status="failed",
                error_code="response_too_large",
            )
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return NotificationResult(
                channel="serverchan",
                status="failed",
                error_code="invalid_response",
            )
        if not isinstance(parsed, dict):
            return NotificationResult(
                channel="serverchan",
                status="failed",
                error_code="invalid_response",
            )
        if parsed.get("code") != 0:
            return NotificationResult(
                channel="serverchan",
                status="failed",
                error_code="rejected",
            )
        return NotificationResult(channel="serverchan", status="sent")


def build_notification_sink(
    config: NotificationConfig,
    *,
    environ: Mapping[str, str] | None = None,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> NotificationSink:
    """Build a sink without reading credentials from configuration files."""
    if not config.enabled or config.channel == "none":
        return NullNotificationSink("disabled")
    values = os.environ if environ is None else environ
    sendkey = values.get("SERVERCHAN_SENDKEY", "")
    if not sendkey:
        return NullNotificationSink("missing_credential")
    return ServerChanNotificationSink(
        sendkey,
        timeout_seconds=config.timeout_seconds,
        max_payload_bytes=config.max_payload_bytes,
        opener=opener,
    )

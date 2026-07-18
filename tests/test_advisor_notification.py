import json
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from urllib.error import URLError

from crypto_quant.advisor.config import NotificationConfig
from crypto_quant.advisor.notification import (
    NotificationMessage,
    NullNotificationSink,
    ServerChanNotificationSink,
    build_notification_sink,
    truncate_utf8,
)


def _message(body: str = "风险提示") -> NotificationMessage:
    return NotificationMessage(
        notification_id="notification-1",
        analysis_run_id="run-1",
        rule_version="advisor-v1",
        event_key="BTC/USDT:risk:high",
        title="Crypto Advisor",
        body=body,
        created_at=datetime(2026, 7, 14, tzinfo=timezone.utc),
    )


class FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self, limit: int = -1) -> bytes:
        return self.payload if limit < 0 else self.payload[:limit]


def test_build_notification_sink_degrades_when_environment_key_is_missing() -> None:
    sink = build_notification_sink(NotificationConfig(), environ={})

    assert isinstance(sink, NullNotificationSink)
    result = sink.send(_message())
    assert result.status == "skipped"
    assert result.error_code == "missing_credential"


def test_build_notification_sink_reads_key_only_from_environment() -> None:
    sink = build_notification_sink(
        NotificationConfig(),
        environ={"SERVERCHAN_SENDKEY": "local-secret-value"},
    )

    assert isinstance(sink, ServerChanNotificationSink)


def test_truncate_utf8_honors_byte_limit_without_splitting_characters() -> None:
    result = truncate_utf8("风险提示" * 20, max_bytes=32, suffix="…")

    assert len(result.encode("utf-8")) <= 32
    assert result.endswith("…")


def test_serverchan_sink_sends_bounded_payload_and_returns_minimal_result() -> None:
    captured: dict[str, object] = {}

    def opener(request: object, *, timeout: int) -> FakeResponse:
        captured["request"] = request
        captured["timeout"] = timeout
        return FakeResponse(json.dumps({"code": 0, "message": "ok"}).encode())

    sink = ServerChanNotificationSink(
        "local-secret-value",
        timeout_seconds=7,
        max_payload_bytes=32,
        opener=opener,
    )
    result = sink.send(_message("风险提示" * 20))

    assert result.status == "sent"
    assert result.error_code is None
    assert result.channel == "serverchan"
    assert captured["timeout"] == 7
    assert "local-secret-value" not in repr(result)


def test_serverchan_sink_never_returns_exception_text_or_secret() -> None:
    def opener(request: object, *, timeout: int) -> FakeResponse:
        del request, timeout
        raise URLError("request failed at /local-secret-value.send")

    sink = ServerChanNotificationSink(
        "local-secret-value",
        opener=opener,
    )
    result = sink.send(_message())

    assert result.status == "failed"
    assert result.error_code == "transport_error"
    assert "local-secret-value" not in repr(result)
    assert "request failed" not in repr(result)


def test_serverchan_sink_retries_one_transient_transport_failure() -> None:
    attempts = 0

    def opener(request: object, *, timeout: int) -> FakeResponse:
        nonlocal attempts
        del request, timeout
        attempts += 1
        if attempts == 1:
            raise URLError("temporary failure")
        return FakeResponse(json.dumps({"code": 0}).encode())

    result = ServerChanNotificationSink(
        "local-secret-value",
        opener=opener,
    ).send(_message())

    assert result.status == "sent"
    assert attempts == 2


def test_serverchan_sink_rejects_oversized_or_invalid_responses() -> None:
    oversized = ServerChanNotificationSink(
        "local-secret-value",
        opener=lambda request, timeout: FakeResponse(b"x" * 65537),
    )
    invalid = ServerChanNotificationSink(
        "local-secret-value",
        opener=lambda request, timeout: FakeResponse(BytesIO(b"not-json").read()),
    )

    assert oversized.send(_message()).error_code == "response_too_large"
    assert invalid.send(_message()).error_code == "invalid_response"


def test_disabled_notification_config_uses_null_sink() -> None:
    config = SimpleNamespace(
        enabled=False,
        channel="none",
        timeout_seconds=10,
        max_payload_bytes=4000,
    )

    sink = build_notification_sink(config, environ={})

    assert isinstance(sink, NullNotificationSink)
    assert sink.send(_message()).error_code == "disabled"

"""Stable public failures for advisor historical validation."""

from __future__ import annotations

from enum import Enum
from typing import Mapping


class DataFailureCode(str, Enum):
    """Machine-readable validation and replay failure codes."""

    CONFIG_MISMATCH = "VALIDATION_CONFIG_MISMATCH"
    DOWNLOAD_FAILED = "DATA_DOWNLOAD_FAILED"
    MALFORMED_ROW = "DATA_MALFORMED_ROW"
    INVALID_OHLCV = "DATA_INVALID_OHLCV"
    DUPLICATE_TIMESTAMP = "DATA_DUPLICATE_TIMESTAMP"
    CONFLICTING_DUPLICATE = "DATA_CONFLICTING_DUPLICATE"
    MISSING_BAR = "DATA_MISSING_BAR"
    HASH_MISMATCH = "DATA_HASH_MISMATCH"
    MANIFEST_MISMATCH = "DATA_MANIFEST_MISMATCH"
    FUTURE_ACCESS = "REPLAY_FUTURE_ACCESS"
    INCOMPLETE_FILL_BAR = "REPLAY_INCOMPLETE_FILL_BAR"


PublicContextValue = str | int | bool | None


class ValidationError(Exception):
    """Validation failure that exposes only stable, sanitized public context."""

    _FORBIDDEN_KEYS = frozenset(
        {
            "url",
            "headers",
            "token",
            "secret",
            "credential",
            "exception",
            "traceback",
            "cause",
        }
    )
    _FORBIDDEN_TEXT = (
        "://",
        "token",
        "secret",
        "sendkey",
        "api_key",
        "webhook",
        "bearer ",
    )

    def __init__(
        self,
        code: DataFailureCode,
        context: Mapping[str, object] | None = None,
    ) -> None:
        self.code = code
        self.context = self._validated_context(context or {})
        super().__init__(code.value)

    def __str__(self) -> str:
        return self.code.value

    def to_public_dict(self) -> dict[str, object]:
        """Return deterministic JSON-safe public failure data."""
        return {
            "error_code": self.code.value,
            "context": dict(sorted(self.context.items())),
        }

    @classmethod
    def _validated_context(
        cls,
        context: Mapping[str, object],
    ) -> dict[str, PublicContextValue]:
        safe: dict[str, PublicContextValue] = {}
        for key, value in context.items():
            lowered_key = key.lower()
            if lowered_key in cls._FORBIDDEN_KEYS:
                raise ValueError("unsafe validation error context")
            if not isinstance(value, (str, int, bool)) and value is not None:
                raise ValueError("unsafe validation error context")
            if isinstance(value, str):
                lowered_value = value.lower()
                if any(marker in lowered_value for marker in cls._FORBIDDEN_TEXT):
                    raise ValueError("unsafe validation error context")
            safe[key] = value
        return safe


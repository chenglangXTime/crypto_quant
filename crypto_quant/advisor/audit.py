"""Append-only audit log for advisor runs."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Unsupported audit value: {type(value).__name__}")


class AuditWriter:
    """Append one JSON object per line without rewriting prior events."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def append(self, event: dict[str, Any]) -> None:
        """Serialize and append one audit event."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            event,
            ensure_ascii=False,
            sort_keys=True,
            default=_json_default,
        )
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()

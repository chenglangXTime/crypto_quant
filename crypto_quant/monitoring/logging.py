"""Structured JSON logging setup."""

from __future__ import annotations

import json
import logging
import logging.handlers
from pathlib import Path
from typing import Any


class JsonFormatter(logging.Formatter):
    """Format logging records as JSON lines."""

    def format(self, record: logging.LogRecord) -> str:
        """Format a log record.

        Args:
            record: Standard logging record.

        Returns:
            JSON encoded log line.
        """
        payload: dict[str, Any] = {
            "level": record.levelname,
            "message": record.getMessage(),
            "module": record.module,
            "created": record.created,
        }
        return json.dumps(payload, separators=(",", ":"))


def configure_json_logging(path: str | Path = "logs/trading.jsonl") -> logging.Logger:
    """Configure rotating JSON logging.

    Args:
        path: Log file path.

    Returns:
        Configured root logger.
    """
    log_path = Path(path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("crypto_quant")
    logger.setLevel(logging.INFO)
    handler = logging.handlers.RotatingFileHandler(log_path, maxBytes=5_000_000, backupCount=5)
    handler.setFormatter(JsonFormatter())
    logger.handlers.clear()
    logger.addHandler(handler)
    return logger

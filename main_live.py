"""Live trading bootstrap in dry-run mode by default."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from crypto_quant.config import load_config
from crypto_quant.events import EventEngine
from crypto_quant.execution.adapters import BinanceExchangeAdapter
from crypto_quant.execution.oms import OrderManagementSystem
from crypto_quant.monitoring.logging import configure_json_logging


async def run_live(config_path: str = "config/live.yaml") -> dict[str, object]:
    """Initialize live trading services.

    Args:
        config_path: Live configuration path.

    Returns:
        Startup status payload.
    """
    root = Path(__file__).resolve().parent
    cfg = load_config(root / config_path)
    logger = configure_json_logging()
    event_engine = EventEngine()
    adapter = BinanceExchangeAdapter(dry_run=cfg.runtime.dry_run)
    OrderManagementSystem(adapter, event_engine)
    logger.info("live services initialized in dry-run mode" if cfg.runtime.dry_run else "live services initialized")
    return {
        "mode": cfg.runtime.mode,
        "dry_run": cfg.runtime.dry_run,
        "symbol": cfg.data.symbol,
        "status": "initialized",
    }


def main() -> None:
    """CLI entry point."""
    print(json.dumps(asyncio.run(run_live()), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()


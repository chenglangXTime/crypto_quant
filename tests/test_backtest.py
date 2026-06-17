from __future__ import annotations

import asyncio
import unittest
from pathlib import Path

from main_backtest import run_backtest


class BacktestTests(unittest.TestCase):
    def test_backtest_runs_end_to_end(self) -> None:
        config = Path("config/backtest.yaml")

        summary = asyncio.run(run_backtest(str(config)))

        self.assertGreaterEqual(int(summary["orders"]), 1)
        self.assertGreaterEqual(int(summary["fills"]), 1)
        self.assertIn("metrics", summary)


if __name__ == "__main__":
    unittest.main()

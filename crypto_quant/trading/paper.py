"""Persistent paper-trading account state."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from crypto_quant.enums import CollateralType, MarketType
from crypto_quant.portfolio.portfolio import Portfolio
from crypto_quant.portfolio.position import Position


class PaperStateStore:
    """JSON persistence for paper-trading portfolio state."""

    def __init__(self, path: str | Path = "state/paper_portfolio.json") -> None:
        self.path = Path(path)

    def load(self, *, starting_cash: Decimal, quote_currency: str) -> Portfolio:
        """Load a portfolio from disk or create a fresh account.

        Args:
            starting_cash: Initial cash when no state exists.
            quote_currency: Quote currency label.

        Returns:
            Portfolio object.
        """
        if not self.path.exists():
            return Portfolio(starting_cash=starting_cash, quote_currency=quote_currency)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        portfolio = Portfolio(starting_cash=Decimal(str(data["cash"])), quote_currency=data["quote_currency"])
        portfolio.realized_fees = Decimal(str(data.get("realized_fees", "0")))
        for symbol, row in data.get("positions", {}).items():
            portfolio.positions[symbol] = self._position_from_mapping(symbol, row)
        return portfolio

    def save(self, portfolio: Portfolio) -> None:
        """Persist a portfolio to disk.

        Args:
            portfolio: Portfolio to persist.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "cash": str(portfolio.cash),
            "quote_currency": portfolio.quote_currency,
            "realized_fees": str(portfolio.realized_fees),
            "positions": {symbol: self._position_to_mapping(pos) for symbol, pos in portfolio.positions.items()},
        }
        self.path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")

    def _position_to_mapping(self, position: Position) -> dict[str, str]:
        return {
            "market_type": position.market_type.value,
            "collateral": position.collateral.value,
            "quantity": str(position.quantity),
            "avg_entry_price": str(position.avg_entry_price),
            "mark_price": str(position.mark_price),
            "realized_pnl": str(position.realized_pnl),
            "funding_accrued": str(position.funding_accrued),
            "leverage": str(position.leverage),
        }

    def _position_from_mapping(self, symbol: str, row: dict[str, Any]) -> Position:
        return Position(
            symbol=symbol,
            market_type=MarketType(row.get("market_type", MarketType.SPOT.value)),
            collateral=CollateralType(row.get("collateral", CollateralType.USDT.value)),
            quantity=Decimal(str(row.get("quantity", "0"))),
            avg_entry_price=Decimal(str(row.get("avg_entry_price", "0"))),
            mark_price=Decimal(str(row.get("mark_price", "0"))),
            realized_pnl=Decimal(str(row.get("realized_pnl", "0"))),
            funding_accrued=Decimal(str(row.get("funding_accrued", "0"))),
            leverage=Decimal(str(row.get("leverage", "1"))),
        )


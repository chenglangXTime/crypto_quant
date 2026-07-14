"""Portfolio tracking for manual position recording."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
import json

from crypto_quant.portfolio.portfolio import PortfolioSnapshot


def _utc_date(timestamp: datetime) -> date:
    """Return a date normalized to UTC, treating legacy naive values as UTC."""
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        return timestamp.date()
    return timestamp.astimezone(timezone.utc).date()


class PortfolioStateError(RuntimeError):
    """Raised when persisted portfolio state cannot be loaded."""


class PortfolioValuationError(RuntimeError):
    """Raised when a non-zero position cannot be valued from trusted marks."""


@dataclass
class ManualPosition:
    """A manually recorded position."""

    symbol: str
    quantity: Decimal
    avg_entry_price: Decimal
    entry_date: datetime
    notes: str = ""
    tags: list[str] = field(default_factory=list)


class PortfolioTracker:
    """Track portfolio state from manual entries or exchange data."""

    def __init__(self, state_file: Path | None = None) -> None:
        self.state_file = state_file or Path("state/manual_portfolio.json")
        self.manual_positions: dict[str, ManualPosition] = {}
        self.cash: Decimal = Decimal("0")
        self.quote_currency: str = "USDT"
        self.history: list[PortfolioSnapshot] = []
        self._load_state()

    def set_cash(self, amount: Decimal, quote: str = "USDT") -> None:
        """Set available cash balance."""
        if not amount.is_finite() or amount < 0:
            raise ValueError("cash must be finite and non-negative")
        if quote != "USDT":
            raise ValueError("only USDT cash is supported in Phase 1")
        self.cash = amount
        self.quote_currency = quote
        self._save_state()

    def add_position(
        self,
        symbol: str,
        quantity: Decimal,
        avg_entry_price: Decimal,
        entry_date: datetime | None = None,
        notes: str = "",
    ) -> None:
        """Add or update a manual position."""
        if symbol not in {"BTC/USDT", "ETH/USDT"}:
            raise ValueError("symbol must be BTC/USDT or ETH/USDT")
        if not quantity.is_finite() or quantity < 0:
            raise ValueError("quantity must be finite and non-negative")
        if not avg_entry_price.is_finite() or avg_entry_price < 0:
            raise ValueError("price must be finite and non-negative")
        self.manual_positions[symbol] = ManualPosition(
            symbol=symbol,
            quantity=quantity,
            avg_entry_price=avg_entry_price,
            entry_date=entry_date or datetime.now(timezone.utc),
            notes=notes,
        )
        self._save_state()

    def remove_position(self, symbol: str) -> bool:
        """Remove a position."""
        if symbol in self.manual_positions:
            del self.manual_positions[symbol]
            self._save_state()
            return True
        return False

    def update_position_price(self, symbol: str, current_price: Decimal) -> Decimal:
        """Update mark price and return unrealized PnL."""
        pos = self.manual_positions.get(symbol)
        if pos is None:
            return Decimal("0")
        return pos.quantity * (current_price - pos.avg_entry_price)

    def position_pct(self, symbol: str, prices: dict[str, Decimal]) -> Decimal:
        """Calculate current-price position value as a fraction of current NAV."""
        nav = self.nav(prices)
        pos = self.manual_positions.get(symbol)
        price = prices.get(symbol)
        if pos is None or price is None or nav <= 0:
            return Decimal("0")
        return abs(pos.quantity * price) / nav

    def total_crypto_value(self, prices: dict[str, Decimal]) -> Decimal:
        """Calculate total crypto value at given prices."""
        total = Decimal("0")
        for symbol, pos in self.manual_positions.items():
            price = prices.get(symbol, Decimal("0"))
            total += pos.quantity * price
        return total

    def nav(self, prices: dict[str, Decimal]) -> Decimal:
        """Calculate total NAV."""
        return self.cash + self.total_crypto_value(prices)

    def crypto_ratio(self, prices: dict[str, Decimal]) -> Decimal:
        """Calculate crypto allocation ratio."""
        nav = self.nav(prices)
        if nav <= 0:
            return Decimal("0")
        return self.total_crypto_value(prices) / nav

    def max_drawdown(self) -> tuple[Decimal, int]:
        """Calculate historical peak-to-trough drawdown and calendar days since high."""
        if not self.history:
            return Decimal("0"), 0
        ordered = sorted(self.history, key=lambda item: item.timestamp)
        running_peak = ordered[0].nav
        largest_drawdown = Decimal("0")
        for snapshot in ordered:
            running_peak = max(running_peak, snapshot.nav)
            if running_peak > 0:
                largest_drawdown = max(
                    largest_drawdown,
                    (running_peak - snapshot.nav) / running_peak,
                )

        all_time_high = max(item.nav for item in ordered)
        latest_high = max(
            item.timestamp for item in ordered if item.nav == all_time_high
        )
        days_since_high = max(
            0,
            (_utc_date(ordered[-1].timestamp) - _utc_date(latest_high)).days,
        )
        return largest_drawdown, days_since_high

    def daily_drawdown(
        self,
        current_nav: Decimal,
        timestamp: datetime | None = None,
    ) -> Decimal:
        """Calculate drawdown from the first stored snapshot on the UTC date."""
        current_time = timestamp or datetime.now(timezone.utc)
        same_day = [
            item
            for item in self.history
            if _utc_date(item.timestamp) == _utc_date(current_time)
        ]
        reference = same_day[0].nav if same_day else current_nav
        if reference <= 0:
            return Decimal("0")
        return max(Decimal("0"), (reference - current_nav) / reference)

    def record_snapshot(
        self,
        prices: dict[str, Decimal],
        timestamp: datetime,
    ) -> PortfolioSnapshot:
        """Record and persist a current-price portfolio snapshot."""
        self.validate_prices(prices)
        snapshot = PortfolioSnapshot(
            timestamp=timestamp,
            nav=self.nav(prices),
            cash=self.cash,
            unrealized_pnl=self.total_unrealized_pnl(prices),
            realized_pnl=Decimal("0"),
            margin_usage=Decimal("0"),
        )
        self.history.append(snapshot)
        self.history = self.history[-10000:]
        self._save_state()
        return snapshot

    def validate_prices(self, prices: dict[str, Decimal]) -> None:
        """Require a finite positive mark for every non-zero manual position."""
        unavailable = []
        for symbol, position in self.manual_positions.items():
            if position.quantity == 0:
                continue
            price = prices.get(symbol)
            if price is None or not price.is_finite() or price <= 0:
                unavailable.append(symbol)
        if unavailable:
            raise PortfolioValuationError(
                "Current valuation unavailable for: " + ", ".join(sorted(unavailable))
            )

    def total_unrealized_pnl(self, prices: dict[str, Decimal]) -> Decimal:
        """Calculate total unrealized PnL."""
        total = Decimal("0")
        for symbol, pos in self.manual_positions.items():
            price = prices.get(symbol, Decimal("0"))
            total += pos.quantity * (price - pos.avg_entry_price)
        return total

    def to_portfolio_brief(self, prices: dict[str, Decimal]) -> Any:
        """Export to portfolio brief format."""
        from crypto_quant.advisor.daily_brief import PortfolioBrief
        nav = self.nav(prices)
        total_crypto = self.total_crypto_value(prices)
        max_dd, days = self.max_drawdown()
        return PortfolioBrief(
            total_nav=nav,
            cash_ratio=(self.cash / nav) if nav > 0 else Decimal("1"),
            crypto_ratio=(total_crypto / nav) if nav > 0 else Decimal("0"),
            total_unrealized_pnl=self.total_unrealized_pnl(prices),
            total_realized_pnl=Decimal("0"),  # Would need trade history
            max_drawdown_pct=max_dd,
            daily_drawdown_pct=self.daily_drawdown(nav),
            days_since_high=days,
            position_count=len(self.manual_positions),
            valuation_status="available",
            snapshot_recorded=True,
        )

    def unavailable_portfolio_brief(self) -> Any:
        """Return an explicitly incomplete portfolio view without inventing marks."""
        from crypto_quant.advisor.daily_brief import PortfolioBrief

        max_dd, days = self.max_drawdown()
        return PortfolioBrief(
            total_nav=self.cash,
            cash_ratio=Decimal("1"),
            crypto_ratio=Decimal("0"),
            total_unrealized_pnl=Decimal("0"),
            total_realized_pnl=Decimal("0"),
            max_drawdown_pct=max_dd,
            daily_drawdown_pct=Decimal("0"),
            days_since_high=days,
            position_count=len(self.manual_positions),
            valuation_status="unavailable",
            snapshot_recorded=False,
        )

    def _load_state(self) -> None:
        """Load state from disk."""
        if not self.state_file.exists():
            return
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise TypeError("portfolio state root must be an object")
            positions = data.get("positions", {})
            if not isinstance(positions, dict):
                raise TypeError("portfolio state positions must be an object")
            history = data.get("history", [])
            if not isinstance(history, list):
                raise TypeError("portfolio state history must be an array")
            cash = Decimal(str(data.get("cash", "0")))
            quote_currency = data.get("quote_currency", "USDT")
            if not cash.is_finite() or cash < 0:
                raise ValueError("cash must be finite and non-negative")
            if quote_currency != "USDT":
                raise ValueError("quote_currency must be USDT")
            loaded_positions: dict[str, ManualPosition] = {}
            for sym, pos in positions.items():
                if sym not in {"BTC/USDT", "ETH/USDT"}:
                    raise ValueError(f"unsupported position symbol: {sym}")
                if not isinstance(pos, dict):
                    raise TypeError("portfolio position must be an object")
                quantity = Decimal(str(pos["quantity"]))
                avg_entry_price = Decimal(str(pos["avg_entry_price"]))
                if not quantity.is_finite() or quantity < 0:
                    raise ValueError("position quantity must be finite and non-negative")
                if not avg_entry_price.is_finite() or avg_entry_price < 0:
                    raise ValueError("entry price must be finite and non-negative")
                loaded_positions[sym] = ManualPosition(
                    symbol=sym,
                    quantity=quantity,
                    avg_entry_price=avg_entry_price,
                    entry_date=datetime.fromisoformat(pos["entry_date"]),
                    notes=pos.get("notes", ""),
                    tags=pos.get("tags", []),
                )
            loaded_history = []
            for item in history[-10000:]:
                if not isinstance(item, dict):
                    raise TypeError("portfolio history item must be an object")
                snapshot = PortfolioSnapshot(
                    timestamp=datetime.fromisoformat(item["timestamp"]),
                    nav=Decimal(str(item["nav"])),
                    cash=Decimal(str(item["cash"])),
                    unrealized_pnl=Decimal(str(item["unrealized_pnl"])),
                    realized_pnl=Decimal(str(item["realized_pnl"])),
                    margin_usage=Decimal(str(item["margin_usage"])),
                )
                financials = (
                    snapshot.nav,
                    snapshot.cash,
                    snapshot.unrealized_pnl,
                    snapshot.realized_pnl,
                    snapshot.margin_usage,
                )
                if any(not value.is_finite() for value in financials):
                    raise ValueError("history values must be finite")
                if snapshot.nav < 0 or snapshot.cash < 0 or snapshot.margin_usage < 0:
                    raise ValueError("history NAV, cash, and margin must be non-negative")
                loaded_history.append(snapshot)
            self.cash = cash
            self.quote_currency = quote_currency
            self.manual_positions = loaded_positions
            self.history = loaded_history
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            InvalidOperation,
            json.JSONDecodeError,
        ) as exc:
            raise PortfolioStateError(
                f"Unable to load portfolio state {self.state_file}: {exc}"
            ) from exc

    def _save_state(self) -> None:
        """Save state to disk."""
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "cash": str(self.cash),
            "quote_currency": self.quote_currency,
            "positions": {
                sym: {
                    "quantity": str(pos.quantity),
                    "avg_entry_price": str(pos.avg_entry_price),
                    "entry_date": pos.entry_date.isoformat(),
                    "notes": pos.notes,
                    "tags": pos.tags,
                }
                for sym, pos in self.manual_positions.items()
            },
            "history": [
                {
                    "timestamp": item.timestamp.isoformat(),
                    "nav": str(item.nav),
                    "cash": str(item.cash),
                    "unrealized_pnl": str(item.unrealized_pnl),
                    "realized_pnl": str(item.realized_pnl),
                    "margin_usage": str(item.margin_usage),
                }
                for item in self.history
            ],
        }
        temporary = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
        temporary.write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        temporary.replace(self.state_file)

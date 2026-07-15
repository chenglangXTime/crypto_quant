"""Portfolio tracking for manual, read-only position recording."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from crypto_quant.portfolio.portfolio import PortfolioSnapshot


class PortfolioStateError(RuntimeError):
    """Raised when persisted portfolio state cannot be loaded."""


class PortfolioValuationError(RuntimeError):
    """Raised when a non-zero position cannot be valued from trusted marks."""


@dataclass(frozen=True, slots=True)
class PortfolioProfile:
    """Retrospective lifetime facts that never seed operational drawdown."""

    lifetime_invested: Decimal | None = None
    lifetime_peak: Decimal | None = None


@dataclass(frozen=True, slots=True)
class PositionValue:
    """Current-price value for one manually recorded position."""

    symbol: str
    quantity: Decimal
    avg_entry_price: Decimal
    current_price: Decimal | None
    market_value: Decimal | None
    cost_basis: Decimal
    unrealized_pnl: Decimal | None
    position_pct: Decimal | None
    role: str


@dataclass(slots=True)
class ManualPosition:
    """A manually recorded position."""

    symbol: str
    quantity: Decimal
    avg_entry_price: Decimal
    recorded_at: datetime
    entry_date: datetime | None = None
    notes: str = ""
    tags: list[str] = field(default_factory=list)


class PortfolioTracker:
    """Track local portfolio state without exchange-account access."""

    def __init__(
        self,
        state_file: Path | None = None,
        *,
        allowed_symbols: frozenset[str] | None = None,
        timezone_name: str = "Asia/Shanghai",
    ) -> None:
        self.state_file = state_file or Path("state/manual_portfolio.json")
        self.allowed_symbols = allowed_symbols or frozenset(
            {"BTC/USDT", "ETH/USDT"}
        )
        self.timezone_name = timezone_name
        self.calendar_timezone = ZoneInfo(timezone_name)
        self.manual_positions: dict[str, ManualPosition] = {}
        self.cash: Decimal = Decimal("0")
        self.quote_currency: str = "USDT"
        self.profile = PortfolioProfile()
        self.history: list[PortfolioSnapshot] = []
        self._load_state()

    def _calendar_date(self, timestamp: datetime) -> date:
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
        return timestamp.astimezone(self.calendar_timezone).date()

    @staticmethod
    def _aware_datetime(value: object, field_name: str) -> datetime:
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError(f"{field_name} must be timezone-aware")
        return parsed

    @staticmethod
    def _optional_profile_decimal(value: object, field_name: str) -> Decimal | None:
        if value is None:
            return None
        parsed = Decimal(str(value))
        if not parsed.is_finite() or parsed < 0:
            raise ValueError(f"{field_name} must be finite and non-negative")
        return parsed

    def set_profile(
        self,
        lifetime_invested: Decimal,
        lifetime_peak: Decimal,
    ) -> None:
        """Store retrospective lifetime facts without changing NAV history."""
        values = {
            "lifetime_invested": lifetime_invested,
            "lifetime_peak": lifetime_peak,
        }
        for name, value in values.items():
            if not value.is_finite() or value < 0:
                raise ValueError(f"{name} must be finite and non-negative")
        self.profile = PortfolioProfile(
            lifetime_invested=lifetime_invested,
            lifetime_peak=lifetime_peak,
        )
        self._save_state()

    def set_cash(self, amount: Decimal, quote: str = "USDT") -> None:
        """Set available cash balance."""
        if not amount.is_finite() or amount < 0:
            raise ValueError("cash must be finite and non-negative")
        if quote != "USDT":
            raise ValueError("only USDT cash is supported")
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
        """Add or update a manual position from user-provided values."""
        if symbol not in self.allowed_symbols:
            raise ValueError(f"symbol is not a configured portfolio symbol: {symbol}")
        if not quantity.is_finite() or quantity < 0:
            raise ValueError("quantity must be finite and non-negative")
        if not avg_entry_price.is_finite() or avg_entry_price < 0:
            raise ValueError("price must be finite and non-negative")
        if entry_date is not None:
            self._calendar_date(entry_date)
        self.manual_positions[symbol] = ManualPosition(
            symbol=symbol,
            quantity=quantity,
            avg_entry_price=avg_entry_price,
            recorded_at=datetime.now(timezone.utc),
            entry_date=entry_date,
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
        """Return unrealized PnL at a supplied public mark."""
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
        return sum(
            (
                position.quantity * prices.get(symbol, Decimal("0"))
                for symbol, position in self.manual_positions.items()
            ),
            Decimal("0"),
        )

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
        """Calculate operational peak-to-trough drawdown and days since high."""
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
            (
                self._calendar_date(ordered[-1].timestamp)
                - self._calendar_date(latest_high)
            ).days,
        )
        return largest_drawdown, days_since_high

    def daily_drawdown(
        self,
        current_nav: Decimal,
        timestamp: datetime | None = None,
    ) -> Decimal:
        """Calculate drawdown from the first snapshot on the Shanghai date."""
        current_time = timestamp or datetime.now(timezone.utc)
        current_date = self._calendar_date(current_time)
        same_day = [
            item
            for item in sorted(self.history, key=lambda row: row.timestamp)
            if self._calendar_date(item.timestamp) == current_date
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
        """Record and persist one complete current-price portfolio snapshot."""
        self._calendar_date(timestamp)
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

    def position_values(
        self,
        prices: dict[str, Decimal],
        *,
        strategy_symbols: frozenset[str],
    ) -> tuple[PositionValue, ...]:
        """Build rows, withholding all percentages when NAV is incomplete."""
        full_valuation = all(
            position.quantity == 0
            or (
                (price := prices.get(symbol)) is not None
                and price.is_finite()
                and price > 0
            )
            for symbol, position in self.manual_positions.items()
        )
        nav = self.nav(prices) if full_valuation else None
        values: list[PositionValue] = []
        for symbol, position in sorted(self.manual_positions.items()):
            if position.quantity == 0:
                continue
            price = prices.get(symbol)
            usable = price is not None and price.is_finite() and price > 0
            market_value = position.quantity * price if usable and price else None
            cost_basis = position.quantity * position.avg_entry_price
            values.append(
                PositionValue(
                    symbol=symbol,
                    quantity=position.quantity,
                    avg_entry_price=position.avg_entry_price,
                    current_price=price if usable else None,
                    market_value=market_value,
                    cost_basis=cost_basis,
                    unrealized_pnl=(
                        market_value - cost_basis
                        if market_value is not None
                        else None
                    ),
                    position_pct=(
                        market_value / nav
                        if market_value is not None and nav and nav > 0
                        else None
                    ),
                    role=(
                        "strategy"
                        if symbol in strategy_symbols
                        else "valuation_only"
                    ),
                )
            )
        return tuple(values)

    def total_unrealized_pnl(self, prices: dict[str, Decimal]) -> Decimal:
        """Calculate total unrealized PnL."""
        return sum(
            (
                position.quantity
                * (prices.get(symbol, Decimal("0")) - position.avg_entry_price)
                for symbol, position in self.manual_positions.items()
            ),
            Decimal("0"),
        )

    def to_portfolio_brief(
        self,
        prices: dict[str, Decimal],
        *,
        positions: tuple[Any, ...] = (),
        strategy_symbols: frozenset[str] | None = None,
        max_position_pct: Decimal = Decimal("1"),
        max_total_crypto_pct: Decimal = Decimal("1"),
    ) -> Any:
        """Export a complete portfolio brief from trusted public marks."""
        from crypto_quant.advisor.daily_brief import PortfolioBrief

        nav = self.nav(prices)
        total_crypto = self.total_crypto_value(prices)
        max_dd, days = self.max_drawdown()
        strategy = strategy_symbols or frozenset({"BTC/USDT", "ETH/USDT"})
        strategy_value = sum(
            (
                position.quantity * prices.get(symbol, Decimal("0"))
                for symbol, position in self.manual_positions.items()
                if symbol in strategy
            ),
            Decimal("0"),
        )
        valuation_only_value = total_crypto - strategy_value
        strategy_limit_symbols = tuple(
            row.symbol
            for row in positions
            if row.role == "strategy"
            and row.position_pct is not None
            and row.position_pct > max_position_pct
        )
        return PortfolioBrief(
            total_nav=nav,
            cash_ratio=(self.cash / nav) if nav > 0 else Decimal("1"),
            crypto_ratio=(total_crypto / nav) if nav > 0 else Decimal("0"),
            total_unrealized_pnl=self.total_unrealized_pnl(prices),
            total_realized_pnl=Decimal("0"),
            max_drawdown_pct=max_dd,
            daily_drawdown_pct=self.daily_drawdown(nav),
            days_since_high=days,
            position_count=sum(
                position.quantity > 0
                for position in self.manual_positions.values()
            ),
            strategy_ratio=(strategy_value / nav) if nav > 0 else Decimal("0"),
            valuation_only_ratio=(
                valuation_only_value / nav if nav > 0 else Decimal("0")
            ),
            positions=positions,
            portfolio_issue_symbols=(),
            total_crypto_limit_exceeded=(
                total_crypto / nav > max_total_crypto_pct if nav > 0 else False
            ),
            strategy_limit_symbols=strategy_limit_symbols,
            valuation_status="available",
            snapshot_recorded=True,
        )

    def unavailable_portfolio_brief(
        self,
        *,
        positions: tuple[Any, ...] = (),
        issue_symbols: tuple[str, ...] = (),
    ) -> Any:
        """Return an incomplete portfolio view without inventing marks."""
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
            position_count=sum(
                position.quantity > 0
                for position in self.manual_positions.values()
            ),
            positions=positions,
            portfolio_issue_symbols=issue_symbols,
            valuation_status="unavailable",
            snapshot_recorded=False,
        )

    def _load_state(self) -> None:
        """Load state strictly; never rewrite an invalid source file."""
        if not self.state_file.exists():
            return
        try:
            with self.state_file.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict):
                raise TypeError("portfolio state root must be an object")
            version = data.get("version", 1)
            if version not in {1, 2}:
                raise ValueError("unsupported portfolio state version")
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

            if version == 2:
                raw_profile = data.get("profile")
                if not isinstance(raw_profile, dict):
                    raise TypeError("portfolio state profile must be an object")
                profile = PortfolioProfile(
                    lifetime_invested=self._optional_profile_decimal(
                        raw_profile.get("lifetime_invested"), "lifetime_invested"
                    ),
                    lifetime_peak=self._optional_profile_decimal(
                        raw_profile.get("lifetime_peak"), "lifetime_peak"
                    ),
                )
            else:
                profile = PortfolioProfile()

            loaded_positions: dict[str, ManualPosition] = {}
            for symbol, position in positions.items():
                if symbol not in self.allowed_symbols:
                    raise ValueError(f"unsupported position symbol: {symbol}")
                if not isinstance(position, dict):
                    raise TypeError("portfolio position must be an object")
                quantity = Decimal(str(position["quantity"]))
                avg_entry_price = Decimal(str(position["avg_entry_price"]))
                if not quantity.is_finite() or quantity < 0:
                    raise ValueError("position quantity must be finite and non-negative")
                if not avg_entry_price.is_finite() or avg_entry_price < 0:
                    raise ValueError("entry price must be finite and non-negative")
                entry_date: datetime | None
                if version == 1:
                    legacy_time = self._aware_datetime(
                        position["entry_date"], "entry_date"
                    )
                    recorded_at = legacy_time
                    entry_date = legacy_time
                else:
                    recorded_at = self._aware_datetime(
                        position["recorded_at"], "recorded_at"
                    )
                    raw_entry_date = position.get("entry_date")
                    entry_date = (
                        self._aware_datetime(raw_entry_date, "entry_date")
                        if raw_entry_date is not None
                        else None
                    )
                notes = position.get("notes", "")
                tags = position.get("tags", [])
                if not isinstance(notes, str) or not isinstance(tags, list) or not all(
                    isinstance(tag, str) for tag in tags
                ):
                    raise TypeError("position notes and tags are malformed")
                loaded_positions[symbol] = ManualPosition(
                    symbol=symbol,
                    quantity=quantity,
                    avg_entry_price=avg_entry_price,
                    recorded_at=recorded_at,
                    entry_date=entry_date,
                    notes=notes,
                    tags=list(tags),
                )

            loaded_history: list[PortfolioSnapshot] = []
            for item in history[-10000:]:
                if not isinstance(item, dict):
                    raise TypeError("portfolio history item must be an object")
                snapshot = PortfolioSnapshot(
                    timestamp=self._aware_datetime(item["timestamp"], "timestamp"),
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
                    raise ValueError(
                        "history NAV, cash, and margin must be non-negative"
                    )
                loaded_history.append(snapshot)

            self.cash = cash
            self.quote_currency = quote_currency
            self.profile = profile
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
        """Save schema-v2 state through an atomic replacement."""
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "version": 2,
            "cash": str(self.cash),
            "quote_currency": self.quote_currency,
            "profile": {
                "lifetime_invested": (
                    str(self.profile.lifetime_invested)
                    if self.profile.lifetime_invested is not None
                    else None
                ),
                "lifetime_peak": (
                    str(self.profile.lifetime_peak)
                    if self.profile.lifetime_peak is not None
                    else None
                ),
            },
            "positions": {
                symbol: {
                    "quantity": str(position.quantity),
                    "avg_entry_price": str(position.avg_entry_price),
                    "recorded_at": position.recorded_at.isoformat(),
                    "entry_date": (
                        position.entry_date.isoformat()
                        if position.entry_date is not None
                        else None
                    ),
                    "notes": position.notes,
                    "tags": position.tags,
                }
                for symbol, position in self.manual_positions.items()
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

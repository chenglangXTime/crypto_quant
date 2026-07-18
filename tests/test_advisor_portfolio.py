"""Tests for durable, current-price advisor portfolio accounting."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import json

import pytest

from crypto_quant.advisor.portfolio_tracker import (
    PortfolioStateError,
    PortfolioTracker,
    PortfolioValuationError,
)


def tracker_with_personal_symbols(tmp_path: Path) -> PortfolioTracker:
    return PortfolioTracker(
        tmp_path / "portfolio.json",
        allowed_symbols=frozenset(
            {"BTC/USDT", "ETH/USDT", "HYPE/USDT", "AAVE/USDT"}
        ),
        timezone_name="Asia/Shanghai",
    )


def test_manual_positions_require_configured_whitelist(tmp_path: Path) -> None:
    tracker = tracker_with_personal_symbols(tmp_path)
    tracker.add_position("HYPE/USDT", Decimal("20"), Decimal("70"))

    with pytest.raises(ValueError, match="configured portfolio symbol"):
        tracker.add_position("UNKNOWN/USDT", Decimal("1"), Decimal("1"))


def test_profile_is_retrospective_and_does_not_seed_drawdown(tmp_path: Path) -> None:
    tracker = tracker_with_personal_symbols(tmp_path)
    tracker.set_profile(
        lifetime_invested=Decimal("80000"),
        lifetime_peak=Decimal("200000"),
    )

    assert tracker.profile.lifetime_invested == Decimal("80000")
    assert tracker.profile.lifetime_peak == Decimal("200000")
    assert tracker.max_drawdown() == (Decimal("0"), 0)


def test_daily_drawdown_uses_asia_shanghai_calendar_day(tmp_path: Path) -> None:
    tracker = tracker_with_personal_symbols(tmp_path)
    tracker.set_cash(Decimal("100"))
    tracker.record_snapshot({}, datetime(2026, 7, 13, 16, 30, tzinfo=timezone.utc))

    assert tracker.daily_drawdown(
        Decimal("90"),
        datetime(2026, 7, 14, 1, 0, tzinfo=timezone.utc),
    ) == Decimal("0.1")


def test_position_values_include_cost_and_role(tmp_path: Path) -> None:
    tracker = tracker_with_personal_symbols(tmp_path)
    tracker.set_cash(Decimal("9000"))
    tracker.add_position("BTC/USDT", Decimal("0.1"), Decimal("79000"))
    tracker.add_position("HYPE/USDT", Decimal("20"), Decimal("70"))

    values = tracker.position_values(
        {"BTC/USDT": Decimal("70000"), "HYPE/USDT": Decimal("63.6")},
        strategy_symbols=frozenset({"BTC/USDT", "ETH/USDT"}),
    )

    by_symbol = {item.symbol: item for item in values}
    assert by_symbol["BTC/USDT"].market_value == Decimal("7000")
    assert by_symbol["BTC/USDT"].unrealized_pnl == Decimal("-900")
    assert by_symbol["HYPE/USDT"].cost_basis == Decimal("1400")
    assert by_symbol["HYPE/USDT"].role == "valuation_only"


def test_partial_position_values_never_publish_partial_percentages(
    tmp_path: Path,
) -> None:
    tracker = tracker_with_personal_symbols(tmp_path)
    tracker.set_cash(Decimal("9000"))
    tracker.add_position("BTC/USDT", Decimal("0.1"), Decimal("79000"))
    tracker.add_position("HYPE/USDT", Decimal("20"), Decimal("70"))

    values = tracker.position_values(
        {"BTC/USDT": Decimal("70000")},
        strategy_symbols=frozenset({"BTC/USDT", "ETH/USDT"}),
    )

    by_symbol = {item.symbol: item for item in values}
    assert by_symbol["BTC/USDT"].market_value == Decimal("7000")
    assert by_symbol["BTC/USDT"].position_pct is None
    assert by_symbol["HYPE/USDT"].market_value is None
    assert by_symbol["HYPE/USDT"].position_pct is None


def test_position_pct_uses_current_price(tmp_path: Path) -> None:
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    tracker.set_cash(Decimal("50000"))
    tracker.add_position("BTC/USDT", Decimal("1"), Decimal("10000"))
    prices = {"BTC/USDT": Decimal("50000")}

    assert tracker.position_pct("BTC/USDT", prices) == Decimal("0.5")


@pytest.mark.parametrize(
    ("operation", "message"),
    [
        (lambda tracker: tracker.set_cash(Decimal("-1")), "cash"),
        (lambda tracker: tracker.set_cash(Decimal("1"), "USD"), "USDT"),
        (
            lambda tracker: tracker.add_position(
                "SOL/USDT", Decimal("1"), Decimal("10")
            ),
            "symbol",
        ),
        (
            lambda tracker: tracker.add_position(
                "BTC/USDT", Decimal("-1"), Decimal("10")
            ),
            "quantity",
        ),
        (
            lambda tracker: tracker.add_position(
                "BTC/USDT", Decimal("1"), Decimal("NaN")
            ),
            "price",
        ),
    ],
)
def test_manual_portfolio_inputs_enforce_phase_one_spot_boundaries(
    tmp_path: Path,
    operation: object,
    message: str,
) -> None:
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    with pytest.raises(ValueError, match=message):
        operation(tracker)  # type: ignore[operator]


def test_record_snapshot_persists_nav_history(tmp_path: Path) -> None:
    state = tmp_path / "portfolio.json"
    tracker = PortfolioTracker(state)
    tracker.set_cash(Decimal("50000"))
    tracker.add_position("BTC/USDT", Decimal("1"), Decimal("40000"))
    first = datetime(2026, 7, 12, tzinfo=timezone.utc)
    second = first + timedelta(days=1)

    tracker.record_snapshot({"BTC/USDT": Decimal("50000")}, first)
    tracker.record_snapshot({"BTC/USDT": Decimal("40000")}, second)

    restored = PortfolioTracker(state)
    drawdown, periods = restored.max_drawdown()
    assert len(restored.history) == 2
    assert restored.history[0].timestamp == first
    assert restored.history[0].nav == Decimal("100000")
    assert restored.history[0].unrealized_pnl == Decimal("10000")
    assert drawdown == Decimal("0.10")
    assert periods == 1


@pytest.mark.parametrize("bad_price", [None, Decimal("NaN"), Decimal("Infinity")])
def test_snapshot_rejects_missing_or_non_finite_price_for_nonzero_position(
    tmp_path: Path,
    bad_price: Decimal | None,
) -> None:
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    tracker.set_cash(Decimal("100"))
    tracker.add_position("BTC/USDT", Decimal("1"), Decimal("50"))
    prices = {} if bad_price is None else {"BTC/USDT": bad_price}

    with pytest.raises(PortfolioValuationError, match="BTC/USDT"):
        tracker.record_snapshot(prices, datetime(2026, 7, 13, tzinfo=timezone.utc))

    assert tracker.history == []


def test_max_drawdown_uses_largest_historical_peak_to_trough_and_calendar_days(
    tmp_path: Path,
) -> None:
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    base = datetime(2026, 7, 1, 23, tzinfo=timezone.utc)
    for day, nav in [(0, "100"), (2, "80"), (4, "120"), (9, "108")]:
        tracker.set_cash(Decimal(nav))
        tracker.record_snapshot({}, base + timedelta(days=day))

    drawdown, days_since_high = tracker.max_drawdown()

    assert drawdown == Decimal("0.20")
    assert days_since_high == 5


def test_corrupt_state_is_visible_and_preserved(tmp_path: Path) -> None:
    state = tmp_path / "portfolio.json"
    state.write_text("not-json", encoding="utf-8")

    with pytest.raises(PortfolioStateError, match="Unable to load portfolio state"):
        PortfolioTracker(state)

    assert state.read_text(encoding="utf-8") == "not-json"


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"positions": []},
        {"history": {}},
    ],
    ids=["root-list", "positions-list", "history-object"],
)
def test_invalid_state_structure_is_visible_and_preserved(
    tmp_path: Path,
    payload: object,
) -> None:
    state = tmp_path / "portfolio.json"
    original = json.dumps(payload)
    state.write_text(original, encoding="utf-8")

    with pytest.raises(PortfolioStateError, match="Unable to load portfolio state"):
        PortfolioTracker(state)

    assert state.read_text(encoding="utf-8") == original


@pytest.mark.parametrize(
    "payload",
    [
        {"quote_currency": "USD"},
        {"cash": "NaN"},
        {
            "positions": {
                "SOL/USDT": {
                    "quantity": "1",
                    "avg_entry_price": "10",
                    "entry_date": "2026-07-13T00:00:00+00:00",
                }
            }
        },
        {
            "positions": {
                "BTC/USDT": {
                    "quantity": "-1",
                    "avg_entry_price": "10",
                    "entry_date": "2026-07-13T00:00:00+00:00",
                }
            }
        },
        {
            "history": [
                {
                    "timestamp": "2026-07-13T00:00:00+00:00",
                    "nav": "-1",
                    "cash": "0",
                    "unrealized_pnl": "0",
                    "realized_pnl": "0",
                    "margin_usage": "0",
                }
            ]
        },
    ],
)
def test_invalid_legacy_financial_state_is_rejected_without_overwrite(
    tmp_path: Path,
    payload: dict[str, object],
) -> None:
    state = tmp_path / "portfolio.json"
    original = json.dumps(payload)
    state.write_text(original, encoding="utf-8")

    with pytest.raises(PortfolioStateError):
        PortfolioTracker(state)

    assert state.read_text(encoding="utf-8") == original


def test_loaded_history_is_trimmed_to_last_10000_snapshots(tmp_path: Path) -> None:
    state = tmp_path / "portfolio.json"
    timestamp = datetime(2026, 7, 12, tzinfo=timezone.utc).isoformat()
    history = [
        {
            "timestamp": timestamp,
            "nav": str(index),
            "cash": "0",
            "unrealized_pnl": "0",
            "realized_pnl": "0",
            "margin_usage": "0",
        }
        for index in range(10001)
    ]
    state.write_text(
        json.dumps({"history": history}, separators=(",", ":")),
        encoding="utf-8",
    )

    tracker = PortfolioTracker(state)

    assert len(tracker.history) == 10000
    assert tracker.history[0].nav == Decimal("1")
    assert tracker.history[-1].nav == Decimal("10000")


def test_daily_drawdown_uses_first_snapshot_from_same_utc_date(tmp_path: Path) -> None:
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    tracker.set_cash(Decimal("100"))
    start = datetime(2026, 7, 12, 1, tzinfo=timezone.utc)
    later = start + timedelta(hours=8)
    tracker.record_snapshot({}, start)

    assert tracker.daily_drawdown(Decimal("90"), later) == Decimal("0.1")
    assert tracker.daily_drawdown(Decimal("110"), later) == Decimal("0")


def test_daily_drawdown_normalizes_offset_timestamps_to_utc(tmp_path: Path) -> None:
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    tracker.set_cash(Decimal("100"))
    offset = timezone(timedelta(hours=-4))
    start = datetime(2026, 7, 12, 23, tzinfo=offset)
    same_utc_date = datetime(2026, 7, 13, 8, tzinfo=timezone.utc)
    tracker.record_snapshot({}, start)

    assert tracker.daily_drawdown(Decimal("90"), same_utc_date) == Decimal("0.1")


def test_state_save_atomically_replaces_destination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = tmp_path / "portfolio.json"
    temporary = state.with_suffix(".json.tmp")
    replacements: list[tuple[Path, Path]] = []
    original_replace = Path.replace

    def record_replace(source: Path, target: Path) -> Path:
        replacements.append((source, target))
        return original_replace(source, target)

    monkeypatch.setattr(Path, "replace", record_replace)
    tracker = PortfolioTracker(state)
    tracker.set_cash(Decimal("100"))

    assert replacements == [(temporary, state)]
    assert state.exists()
    assert not temporary.exists()


def test_saved_state_is_version_two_and_profile_round_trips(tmp_path: Path) -> None:
    state = tmp_path / "portfolio.json"
    tracker = tracker_with_personal_symbols(tmp_path)
    tracker.set_profile(Decimal("80000"), Decimal("200000"))
    tracker.add_position("HYPE/USDT", Decimal("20"), Decimal("70"))

    payload = json.loads(state.read_text(encoding="utf-8"))
    restored = PortfolioTracker(
        state,
        allowed_symbols=tracker.allowed_symbols,
        timezone_name="Asia/Shanghai",
    )

    assert payload["version"] == 2
    assert payload["profile"] == {
        "lifetime_invested": "80000",
        "lifetime_peak": "200000",
    }
    assert restored.profile == tracker.profile


def test_unknown_state_version_is_rejected_without_overwrite(tmp_path: Path) -> None:
    state = tmp_path / "portfolio.json"
    original = json.dumps(
        {
            "version": 99,
            "cash": "0",
            "quote_currency": "USDT",
            "positions": {},
            "history": [],
        }
    )
    state.write_text(original, encoding="utf-8")

    with pytest.raises(PortfolioStateError, match="Unable to load portfolio state"):
        PortfolioTracker(state)

    assert state.read_text(encoding="utf-8") == original

"""Walk-forward optimization windows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True, slots=True)
class WalkForwardWindow:
    """Single walk-forward train and test window."""

    train_start: datetime
    train_end: datetime
    test_start: datetime
    test_end: datetime


class WalkForwardOptimizer:
    """Generate anchored or unanchored walk-forward windows."""

    def generate_windows(
        self,
        *,
        start: datetime,
        end: datetime,
        train_span: timedelta,
        test_span: timedelta,
        anchored: bool = True,
    ) -> list[WalkForwardWindow]:
        """Generate walk-forward windows.

        Args:
            start: First possible training timestamp.
            end: Final exclusive timestamp.
            train_span: In-sample window length.
            test_span: Out-of-sample window length.
            anchored: Whether train start stays fixed.

        Returns:
            Ordered walk-forward windows.
        """
        windows: list[WalkForwardWindow] = []
        train_start = start
        train_end = start + train_span
        while train_end + test_span <= end:
            windows.append(WalkForwardWindow(train_start, train_end, train_end, train_end + test_span))
            train_end += test_span
            if not anchored:
                train_start += test_span
        return windows


"""Prometheus-compatible in-memory metrics registry."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(slots=True)
class Metric:
    """Single numeric metric sample."""

    name: str
    value: Decimal
    labels: dict[str, str]


class MetricsRegistry:
    """Small Prometheus text exposition registry."""

    def __init__(self) -> None:
        self._metrics: dict[str, Metric] = {}

    def set_gauge(self, name: str, value: Decimal, labels: dict[str, str] | None = None) -> None:
        """Set a gauge metric.

        Args:
            name: Metric name.
            value: Numeric metric value.
            labels: Optional label mapping.
        """
        labels = labels or {}
        key = self._key(name, labels)
        self._metrics[key] = Metric(name, value, labels)

    def render_prometheus(self) -> str:
        """Render metrics in Prometheus text format.

        Returns:
            Prometheus-compatible metric text.
        """
        lines = []
        for metric in self._metrics.values():
            labels = ",".join(f'{key}="{value}"' for key, value in sorted(metric.labels.items()))
            suffix = f"{{{labels}}}" if labels else ""
            lines.append(f"{metric.name}{suffix} {metric.value}")
        return "\n".join(lines) + ("\n" if lines else "")

    def _key(self, name: str, labels: dict[str, str]) -> str:
        return name + "|" + "|".join(f"{key}={value}" for key, value in sorted(labels.items()))


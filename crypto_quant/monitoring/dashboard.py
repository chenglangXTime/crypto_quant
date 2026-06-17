"""Optional FastAPI dashboard factory."""

from __future__ import annotations

from crypto_quant.monitoring.metrics import MetricsRegistry
from crypto_quant.portfolio.portfolio import Portfolio


def create_dashboard_app(portfolio: Portfolio, metrics: MetricsRegistry) -> object:
    """Create a FastAPI dashboard app when FastAPI is installed.

    Args:
        portfolio: Portfolio instance to expose.
        metrics: Metrics registry.

    Returns:
        FastAPI app object.
    """
    try:
        from fastapi import FastAPI
    except ModuleNotFoundError as exc:
        raise RuntimeError("Dashboard requires fastapi to be installed.") from exc
    app = FastAPI(title="Crypto Quant Dashboard")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/portfolio")
    def portfolio_state() -> dict[str, str]:
        return {"nav": str(portfolio.nav()), "cash": str(portfolio.cash)}

    @app.get("/metrics")
    def prometheus_metrics() -> str:
        return metrics.render_prometheus()

    return app


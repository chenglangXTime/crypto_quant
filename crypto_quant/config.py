"""Configuration loading with Pydantic models and a dataclass fallback."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

try:
    from pydantic import BaseModel, ConfigDict, Field

    HAS_PYDANTIC = True
except ModuleNotFoundError:
    BaseModel = object  # type: ignore[assignment]
    ConfigDict = dict  # type: ignore[assignment]
    Field = None  # type: ignore[assignment]
    HAS_PYDANTIC = False


if HAS_PYDANTIC:

    class RuntimeConfig(BaseModel):
        """Runtime mode and latency settings."""

        model_config = ConfigDict(frozen=True)

        mode: str = "backtest"
        dry_run: bool = True
        latency_ms: int = 0

    class DataConfig(BaseModel):
        """Market data source settings."""

        model_config = ConfigDict(frozen=True)

        gateway: str = "local"
        csv_path: str = ""
        symbol: str = "BTC/USDT"
        interval: str = "1h"
        exchange: str = "LOCAL"
        base_url: str = "https://api.binance.com"

    class StrategyConfig(BaseModel):
        """Strategy class and external parameters."""

        model_config = ConfigDict(frozen=True)

        name: str = "donchian_momentum"
        parameters: dict[str, Any] = Field(default_factory=dict)

    class PortfolioConfig(BaseModel):
        """Initial account settings."""

        model_config = ConfigDict(frozen=True)

        starting_cash: Decimal = Decimal("100000")
        quote_currency: str = "USDT"

    class RiskConfig(BaseModel):
        """Global risk limits."""

        model_config = ConfigDict(frozen=True)

        max_position_abs: Decimal = Decimal("50000")
        max_position_nav_pct: Decimal = Decimal("0.40")
        max_daily_drawdown_pct: Decimal = Decimal("0.05")
        max_total_drawdown_pct: Decimal = Decimal("0.12")
        max_correlation: Decimal = Decimal("0.85")
        order_limit_per_minute: int = 10

    class ExecutionConfig(BaseModel):
        """Execution simulation and live settings."""

        model_config = ConfigDict(frozen=True)

        slippage_bps: Decimal = Decimal("2")
        maker_fee_bps: Decimal = Decimal("1")
        taker_fee_bps: Decimal = Decimal("4")
        latency_ms: int = 0

    class TradingSystemConfig(BaseModel):
        """Root trading system configuration."""

        model_config = ConfigDict(frozen=True)

        runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
        data: DataConfig = Field(default_factory=DataConfig)
        strategy: StrategyConfig = Field(default_factory=StrategyConfig)
        portfolio: PortfolioConfig = Field(default_factory=PortfolioConfig)
        risk: RiskConfig = Field(default_factory=RiskConfig)
        execution: ExecutionConfig = Field(default_factory=ExecutionConfig)

        @classmethod
        def from_dict(cls, data: dict[str, Any]) -> "TradingSystemConfig":
            """Build a validated config object from a dictionary.

            Args:
                data: Raw configuration mapping.

            Returns:
                Validated root configuration.
            """
            return cls.model_validate(data)

else:

    @dataclass(frozen=True, slots=True)
    class RuntimeConfig:
        """Runtime mode and latency settings."""

        mode: str = "backtest"
        dry_run: bool = True
        latency_ms: int = 0

    @dataclass(frozen=True, slots=True)
    class DataConfig:
        """Market data source settings."""

        gateway: str = "local"
        csv_path: str = ""
        symbol: str = "BTC/USDT"
        interval: str = "1h"
        exchange: str = "LOCAL"
        base_url: str = "https://api.binance.com"

    @dataclass(frozen=True, slots=True)
    class StrategyConfig:
        """Strategy class and external parameters."""

        name: str = "donchian_momentum"
        parameters: dict[str, Any] = field(default_factory=dict)

    @dataclass(frozen=True, slots=True)
    class PortfolioConfig:
        """Initial account settings."""

        starting_cash: Decimal = Decimal("100000")
        quote_currency: str = "USDT"

    @dataclass(frozen=True, slots=True)
    class RiskConfig:
        """Global risk limits."""

        max_position_abs: Decimal = Decimal("50000")
        max_position_nav_pct: Decimal = Decimal("0.40")
        max_daily_drawdown_pct: Decimal = Decimal("0.05")
        max_total_drawdown_pct: Decimal = Decimal("0.12")
        max_correlation: Decimal = Decimal("0.85")
        order_limit_per_minute: int = 10

    @dataclass(frozen=True, slots=True)
    class ExecutionConfig:
        """Execution simulation and live settings."""

        slippage_bps: Decimal = Decimal("2")
        maker_fee_bps: Decimal = Decimal("1")
        taker_fee_bps: Decimal = Decimal("4")
        latency_ms: int = 0

    @dataclass(frozen=True, slots=True)
    class TradingSystemConfig:
        """Root trading system configuration."""

        runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
        data: DataConfig = field(default_factory=DataConfig)
        strategy: StrategyConfig = field(default_factory=StrategyConfig)
        portfolio: PortfolioConfig = field(default_factory=PortfolioConfig)
        risk: RiskConfig = field(default_factory=RiskConfig)
        execution: ExecutionConfig = field(default_factory=ExecutionConfig)

        @classmethod
        def from_dict(cls, data: dict[str, Any]) -> "TradingSystemConfig":
            """Build a config object from a dictionary.

            Args:
                data: Raw configuration mapping.

            Returns:
                Root configuration with Decimal fields normalized.
            """
            return cls(
                runtime=RuntimeConfig(**data.get("runtime", {})),
                data=DataConfig(**data.get("data", {})),
                strategy=StrategyConfig(**data.get("strategy", {})),
                portfolio=PortfolioConfig(
                    starting_cash=Decimal(str(data.get("portfolio", {}).get("starting_cash", "100000"))),
                    quote_currency=data.get("portfolio", {}).get("quote_currency", "USDT"),
                ),
                risk=RiskConfig(
                    max_position_abs=Decimal(str(data.get("risk", {}).get("max_position_abs", "50000"))),
                    max_position_nav_pct=Decimal(str(data.get("risk", {}).get("max_position_nav_pct", "0.40"))),
                    max_daily_drawdown_pct=Decimal(
                        str(data.get("risk", {}).get("max_daily_drawdown_pct", "0.05"))
                    ),
                    max_total_drawdown_pct=Decimal(
                        str(data.get("risk", {}).get("max_total_drawdown_pct", "0.12"))
                    ),
                    max_correlation=Decimal(str(data.get("risk", {}).get("max_correlation", "0.85"))),
                    order_limit_per_minute=int(data.get("risk", {}).get("order_limit_per_minute", 10)),
                ),
                execution=ExecutionConfig(
                    slippage_bps=Decimal(str(data.get("execution", {}).get("slippage_bps", "2"))),
                    maker_fee_bps=Decimal(str(data.get("execution", {}).get("maker_fee_bps", "1"))),
                    taker_fee_bps=Decimal(str(data.get("execution", {}).get("taker_fee_bps", "4"))),
                    latency_ms=int(data.get("execution", {}).get("latency_ms", 0)),
                ),
            )


def load_config(path: str | Path) -> TradingSystemConfig:
    """Load a config file and apply environment overrides.

    Args:
        path: JSON-compatible YAML file path.

    Returns:
        Validated trading system configuration.
    """
    raw = _load_mapping(Path(path))
    _apply_env_overrides(raw)
    return TradingSystemConfig.from_dict(raw)


def _load_mapping(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    try:
        import yaml

        loaded = yaml.safe_load(text)
    except ModuleNotFoundError:
        loaded = json.loads(text)
    if not isinstance(loaded, dict):
        raise ValueError(f"Config root must be an object: {path}")
    return loaded


def _apply_env_overrides(raw: dict[str, Any]) -> None:
    runtime = raw.setdefault("runtime", {})
    portfolio = raw.setdefault("portfolio", {})
    data = raw.setdefault("data", {})
    if "CQ_MODE" in os.environ:
        runtime["mode"] = os.environ["CQ_MODE"]
    if "CQ_DRY_RUN" in os.environ:
        runtime["dry_run"] = os.environ["CQ_DRY_RUN"].lower() in {"1", "true", "yes"}
    if "CQ_STARTING_CASH" in os.environ:
        portfolio["starting_cash"] = os.environ["CQ_STARTING_CASH"]
    if "CQ_CSV_PATH" in os.environ:
        data["csv_path"] = os.environ["CQ_CSV_PATH"]
    if "CQ_BINANCE_BASE_URL" in os.environ:
        data["base_url"] = os.environ["CQ_BINANCE_BASE_URL"]

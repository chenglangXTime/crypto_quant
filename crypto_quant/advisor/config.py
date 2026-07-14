from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class PortfolioPolicyConfig:
    max_position_pct: Decimal = Decimal("0.25")
    max_total_crypto_pct: Decimal = Decimal("0.50")


@dataclass(frozen=True, slots=True)
class MarketStateConfig:
    donchian_window_1h: int = 20
    donchian_window_4h: int = 18
    donchian_window_1d: int = 7
    volatility_period: int = 14
    consolidation_threshold: Decimal = Decimal("0.03")
    high_volatility_threshold: Decimal = Decimal("0.05")


@dataclass(frozen=True, slots=True)
class SignalFusionConfig:
    volatility_reduce_threshold: Decimal = Decimal("0.04")
    consolidation_reduce_threshold: Decimal = Decimal("0.03")
    trend_follow_min_confidence: Decimal = Decimal("0.70")
    cooldown_after_loss_bars: int = 72


@dataclass(frozen=True, slots=True)
class AdvisorRiskConfig:
    max_daily_drawdown_pct: Decimal = Decimal("0.02")
    max_total_drawdown_pct: Decimal = Decimal("0.08")
    max_return_correlation: Decimal = Decimal("0.85")


@dataclass(frozen=True, slots=True)
class DataQualityConfig:
    required_bars: dict[str, int]
    max_age_minutes: dict[str, int]
    max_cross_source_deviation_pct: Decimal


@dataclass(frozen=True, slots=True)
class AgentConfig:
    rule_version: str
    symbols: tuple[str, ...]
    intervals: tuple[str, ...]
    report_interval_hours: int
    timezone_offset: int
    portfolio: PortfolioPolicyConfig
    market_state: MarketStateConfig
    signal_fusion: SignalFusionConfig
    risk: AdvisorRiskConfig
    data_quality: DataQualityConfig

    @property
    def max_position_pct(self) -> Decimal:
        return self.portfolio.max_position_pct

    @property
    def max_total_crypto_pct(self) -> Decimal:
        return self.portfolio.max_total_crypto_pct

    @property
    def max_daily_drawdown_pct(self) -> Decimal:
        return self.risk.max_daily_drawdown_pct

    @property
    def max_total_drawdown_pct(self) -> Decimal:
        return self.risk.max_total_drawdown_pct


def _decimal(section: dict[str, Any], key: str, default: str) -> Decimal:
    return Decimal(str(section.get(key, default)))


def load_agent_config(path: str | Path) -> AgentConfig:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    agent = raw.get("agent", {})
    portfolio = raw.get("portfolio", {})
    market = raw.get("market_state", {})
    signal = raw.get("signal_fusion", {})
    risk = raw.get("risk", {})
    quality = raw.get("data_quality", {})

    config = AgentConfig(
        rule_version=str(raw.get("rule_version", "advisor-v1")),
        symbols=tuple(agent.get("symbols", ["BTC/USDT", "ETH/USDT"])),
        intervals=tuple(agent.get("intervals", ["1h", "4h", "1d"])),
        report_interval_hours=int(agent.get("report_interval_hours", 24)),
        timezone_offset=int(agent.get("timezone_offset", 8)),
        portfolio=PortfolioPolicyConfig(
            max_position_pct=_decimal(portfolio, "max_position_pct", "0.25"),
            max_total_crypto_pct=_decimal(portfolio, "max_total_crypto_pct", "0.50"),
        ),
        market_state=MarketStateConfig(
            donchian_window_1h=int(market.get("donchian_window_1h", 20)),
            donchian_window_4h=int(market.get("donchian_window_4h", 18)),
            donchian_window_1d=int(market.get("donchian_window_1d", 7)),
            volatility_period=int(market.get("volatility_period", 14)),
            consolidation_threshold=_decimal(market, "consolidation_threshold", "0.03"),
            high_volatility_threshold=_decimal(
                market, "high_volatility_threshold", "0.05"
            ),
        ),
        signal_fusion=SignalFusionConfig(
            volatility_reduce_threshold=_decimal(
                signal, "volatility_reduce_threshold", "0.04"
            ),
            consolidation_reduce_threshold=_decimal(
                signal, "consolidation_reduce_threshold", "0.03"
            ),
            trend_follow_min_confidence=_decimal(
                signal, "trend_follow_min_confidence", "0.70"
            ),
            cooldown_after_loss_bars=int(signal.get("cooldown_after_loss_bars", 72)),
        ),
        risk=AdvisorRiskConfig(
            max_daily_drawdown_pct=_decimal(risk, "max_daily_drawdown_pct", "0.02"),
            max_total_drawdown_pct=_decimal(risk, "max_total_drawdown_pct", "0.08"),
            max_return_correlation=_decimal(risk, "max_return_correlation", "0.85"),
        ),
        data_quality=DataQualityConfig(
            required_bars={
                str(key): int(value)
                for key, value in quality.get(
                    "required_bars", {"1h": 25, "4h": 20, "1d": 35}
                ).items()
            },
            max_age_minutes={
                str(key): int(value)
                for key, value in quality.get(
                    "max_age_minutes", {"1h": 120, "4h": 480, "1d": 2880}
                ).items()
            },
            max_cross_source_deviation_pct=_decimal(
                quality, "max_cross_source_deviation_pct", "0.02"
            ),
        ),
    )
    if config.portfolio.max_total_crypto_pct < config.portfolio.max_position_pct:
        raise ValueError("max_total_crypto_pct must be >= max_position_pct")
    if set(config.symbols) != {"BTC/USDT", "ETH/USDT"}:
        raise ValueError("symbols must contain exactly BTC/USDT and ETH/USDT")
    if set(config.intervals) != {"1h", "4h", "1d"}:
        raise ValueError("intervals must contain exactly 1h, 4h, and 1d")
    for value in (
        config.portfolio.max_position_pct,
        config.portfolio.max_total_crypto_pct,
        config.risk.max_daily_drawdown_pct,
        config.risk.max_total_drawdown_pct,
        config.risk.max_return_correlation,
    ):
        if value < 0 or value > 1:
            raise ValueError("percentage configuration values must be between 0 and 1")
    return config

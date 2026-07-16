import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from inspect import Parameter, signature
from pathlib import Path

import pytest

from crypto_quant.advisor.agent import InvestmentAdvisorAgent
from crypto_quant.advisor.audit import AuditWriter
from crypto_quant.advisor.config import load_agent_config
from crypto_quant.advisor.daily_brief import DailyBriefGenerator
from crypto_quant.advisor.portfolio_tracker import PortfolioTracker
from crypto_quant.advisor.valuation_quotes import QuoteQuality, ValuationQuote
from tests.test_advisor_orchestration import (
    FakeMarketData,
    FakeValuationQuoteService,
    good_quote,
)


def test_audit_writer_appends_versioned_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "advisor-runs.jsonl"
    writer = AuditWriter(path)
    writer.append(
        {
            "analysis_run_id": "run-1",
            "as_of": datetime(2026, 7, 13, tzinfo=timezone.utc),
            "rule_version": "advisor-v1",
            "action": "观望",
        }
    )
    writer.append(
        {
            "analysis_run_id": "run-2",
            "as_of": datetime(2026, 7, 14, tzinfo=timezone.utc),
            "rule_version": "advisor-v2",
            "action": "持有",
        }
    )
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [row["analysis_run_id"] for row in rows] == ["run-1", "run-2"]
    assert rows[0]["as_of"] == "2026-07-13T00:00:00+00:00"
    assert rows[1]["rule_version"] == "advisor-v2"


def test_daily_brief_metadata_is_required_keyword_only() -> None:
    parameters = signature(DailyBriefGenerator.generate).parameters
    for name in ("analysis_run_id", "rule_version"):
        parameter = parameters[name]
        assert parameter.kind is Parameter.KEYWORD_ONLY
        assert parameter.default is Parameter.empty


def _all_keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {
            key
            for child in value.values()
            for key in _all_keys(child)
        }
    if isinstance(value, list):
        return {key for child in value for key in _all_keys(child)}
    return set()


@pytest.mark.asyncio
async def test_daily_cycle_appends_one_complete_audit_event(tmp_path: Path) -> None:
    now = datetime(2026, 7, 13, tzinfo=timezone.utc)
    audit_path = tmp_path / "advisor-runs.jsonl"
    tracker = PortfolioTracker(tmp_path / "portfolio.json")
    tracker.set_cash(Decimal("100000"))
    agent = InvestmentAdvisorAgent(
        load_agent_config("config/agent.yaml"),
        market_data=FakeMarketData(now),
        portfolio_tracker=tracker,
        audit_writer=AuditWriter(audit_path),
    )

    brief = await agent.run_daily_cycle(now=now)

    rows = [json.loads(line) for line in audit_path.read_text().splitlines()]
    assert len(rows) == 1
    row = rows[0]
    assert brief.analysis_run_id == row["analysis_run_id"]
    assert brief.rule_version == row["rule_version"] == "advisor-v1.1"
    assert row["as_of"] == now.isoformat()
    assert row["portfolio_nav"] == "100000"
    assert row["symbols"] == [
        {
            "action": item.advice_action,
            "current_position_pct": str(item.current_position),
            "data_quality": item.data_quality,
            "risk_level": item.risk_level,
            "source_timestamp": item.source_timestamp.isoformat(),
            "symbol": item.symbol,
            "target_position_pct": str(item.target_position),
            "trigger": item.trigger,
        }
        for item in brief.symbol_sections
    ]
    assert row["input_summary"] == [
        {
            "data_quality": item.data_quality,
            "latest_price": str(item.price),
            "quality_by_interval": item.quality_by_interval,
            "source": item.source,
            "source_timestamp": item.source_timestamp.isoformat(),
            "source_timestamps": {
                key: value.isoformat() if value else None
                for key, value in item.source_timestamps.items()
            },
            "symbol": item.symbol,
        }
        for item in brief.symbol_sections
    ]
    markdown = agent.brief_generator.render_markdown(brief)
    assert f"分析运行 ID: `{brief.analysis_run_id}`" in markdown
    assert f"规则版本: `{brief.rule_version}`" in markdown


@pytest.mark.asyncio
async def test_injected_portfolio_tracker_keeps_default_audit_in_same_state_root(
    tmp_path: Path,
    monkeypatch,
) -> None:
    now = datetime(2026, 7, 13, tzinfo=timezone.utc)
    config = load_agent_config("config/agent.yaml")
    working = tmp_path / "working"
    working.mkdir()
    monkeypatch.chdir(working)
    isolated = tmp_path / "isolated"
    tracker = PortfolioTracker(isolated / "portfolio.json")
    tracker.set_cash(Decimal("100000"))
    agent = InvestmentAdvisorAgent(
        config,
        market_data=FakeMarketData(now),
        portfolio_tracker=tracker,
    )

    await agent.run_daily_cycle(now=now)

    assert (isolated / "advisor-runs.jsonl").is_file()
    assert not (working / "state" / "advisor-runs.jsonl").exists()


@pytest.mark.asyncio
async def test_portfolio_quote_audit_is_normalized_and_sensitive_free(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 7, 13, tzinfo=timezone.utc)
    audit_path = tmp_path / "advisor-runs.jsonl"
    config = load_agent_config("config/agent.yaml")
    tracker = PortfolioTracker(
        tmp_path / "portfolio.json",
        allowed_symbols=config.allowed_position_symbols,
    )
    tracker.set_cash(Decimal("9000"))
    tracker.add_position("BTC/USDT", Decimal("0.1"), Decimal("79000"))
    tracker.add_position("HYPE/USDT", Decimal("20"), Decimal("70"))
    hype_quote = ValuationQuote(
        symbol="HYPE/USDT",
        price=Decimal("63.6"),
        quality=QuoteQuality.SINGLE_SOURCE,
        sources=("COINGECKO",),
        source_timestamp=now,
        retrieved_at=now,
        issue_codes=("exchange_unavailable",),
    )
    agent = InvestmentAdvisorAgent(
        config,
        market_data=FakeMarketData(now),
        valuation_quotes=FakeValuationQuoteService(
            {
                "BTC/USDT": good_quote("BTC/USDT", "70000", now),
                "HYPE/USDT": hype_quote,
            }
        ),
        portfolio_tracker=tracker,
        audit_writer=AuditWriter(audit_path),
    )

    await agent.run_daily_cycle(now=now)

    row = json.loads(audit_path.read_text(encoding="utf-8").strip())
    quotes = {
        item["symbol"]: item
        for item in row["portfolio_valuation"]["quotes"]
    }
    assert quotes["BTC/USDT"] == {
        "symbol": "BTC/USDT",
        "quality": "cross_checked",
        "sources": ["BINANCE", "COINGECKO"],
        "source_timestamp": now.isoformat(),
        "issue_codes": [],
    }
    assert quotes["HYPE/USDT"] == {
        "symbol": "HYPE/USDT",
        "quality": "single_source",
        "sources": ["COINGECKO"],
        "source_timestamp": now.isoformat(),
        "issue_codes": ["exchange_unavailable"],
    }
    keys = _all_keys(row)
    assert {"title", "body"}.isdisjoint(keys)
    assert not any(
        re.search(r"(?:credential|secret|password|token|sendkey|api[_-]?key)", key, re.I)
        for key in keys
    )
    serialized = json.dumps(row, ensure_ascii=False).lower()
    assert "https://" not in serialized
    assert "raw provider exception" not in serialized
    assert "serverchan_sendkey" not in serialized

# Crypto Quant System

Production-oriented cryptocurrency quantitative investment system in Python. The
first runnable slice is an event-driven BTC/USDT 1h backtest with a 20-period
Donchian momentum strategy, local data replay, risk checks, simulated execution,
and portfolio accounting.

## Architecture

```text
+-------------------------------------------------------------+
|                    Strategy Layer                           |
|  Alpha generation: Donchian momentum, pair trading           |
+-------------------------------------------------------------+
|                    Risk Management Layer                     |
|  Position sizing, drawdown control, throttling, kill switch  |
+-------------------------------------------------------------+
|                    Execution Layer                           |
|  OMS, exchange adapters, TWAP/VWAP, slippage and fee model   |
+-------------------------------------------------------------+
|                    Data & State Layer                        |
|  Market data ingestion, portfolio state, persistence hooks   |
+-------------------------------------------------------------+
|                    Infrastructure Layer                      |
|  Event bus, logging, metrics, exchange connectivity          |
+-------------------------------------------------------------+
```

## Quickstart

```bash
python3 main_backtest.py
```

The command uses `config/backtest.yaml` and `datasets/btc_usdt_1h.csv`. The
configuration file is valid YAML encoded as JSON so it can run without PyYAML in
minimal environments.

## Trading Workbench

The operator CLI connects to external market data, previews the Donchian signal,
and can run paper trades with persistent local state:

```bash
python3 main_trader.py market --symbols BTC/USDT
python3 main_trader.py signal --symbol BTC/USDT --interval 1h --window 20 --quote 100
python3 main_trader.py preflight --symbol BTC/USDT --side BUY --quote 10
python3 main_trader.py paper --symbol BTC/USDT --side BUY --quote 10
python3 main_trader.py paper-portfolio --symbol BTC/USDT
python3 main_trader.py run-once --symbol BTC/USDT --mode preview --quote 100
```

Market data uses Binance Spot REST first, then Binance.US, then CoinGecko for
latest price and OHLC fallback. Paper-trading state is stored under `state/` and
ignored by git.

Signed exchange checks and live order submission are intentionally gated:

```bash
export BINANCE_API_KEY="..."
export BINANCE_API_SECRET="..."
python3 main_trader.py account
python3 main_trader.py test-order --symbol BTC/USDT --side BUY --quote 10 --confirm-test
export CQ_ENABLE_LIVE_TRADING=true
python3 main_trader.py live-order --symbol BTC/USDT --side BUY --quote 10 --confirm-live
```

`preflight` fetches exchange trading rules from `exchangeInfo`, normalizes
quantity and price to symbol filters, checks minimum notional, then runs local
risk limits. If exchange rules are unavailable, it returns a structured rejection
instead of sending anything. `test-order` calls Binance's signed test-order
endpoint and does not create a real order.

Use an exchange endpoint that is legal and available in your jurisdiction. You
can switch the public market base URL with `CQ_BINANCE_BASE_URL`, for example
`https://api.binance.us`.

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,monitoring]"
```

## Tests

```bash
pytest
```

The core execution and risk tests are designed for deterministic behavior. The
current workspace may not have pytest or all optional dependencies installed; the
package itself declares them in `pyproject.toml`.

## Read-Only Investment Advisor

> **READ-ONLY BOUNDARY:** this advisor reads public BTC/USDT and ETH/USDT spot
> data only. It never accepts exchange API keys, signs requests, places or
> cancels orders, withdraws funds, or uses leverage. Positions and USDT cash are
> entered manually and stored locally. Every output is decision support for a
> human to review, not an executable trade instruction.

Strategy analysis and structured advice remain limited to `BTC/USDT` and
`ETH/USDT`. The configured `HYPE/USDT`, `AAVE/USDT`, `SUI/USDT`, `SOL/USDT`,
`ORDI/USDT`, `FET/USDT`, and `TRUMP/USDT` holdings use public point-in-time
quotes only for NAV, allocation, profit/loss, drawdown, and portfolio-risk
controls. These valuation-only assets never receive market-state analysis,
target allocations, add/reduce actions, or action-change alerts.

The personal risk policy caps BTC and ETH at 35% each and all non-USDT exposure
at 60%. Asia/Shanghai daily drawdown of 5% or operational drawdown of 10%
blocks risk increases. Quotes older than 30 minutes are stale; two fresh public
sources differing by more than 2% are conflicted. If any non-zero holding lacks
a usable mark, the advisor withholds current NAV and allocation percentages,
does not record a NAV snapshot, and prohibits increased BTC/ETH exposure.

Do not use `main_trader.py`, any live-order command, or private exchange
credentials as part of the advisor workflow. The older trading workbench above
is a separate subsystem and is not imported by `crypto_quant/advisor/` or
`main_agent.py`.

```bash
.venv/bin/python main_agent.py cash 100000
.venv/bin/python main_agent.py position add BTC/USDT 0.25 60000
.venv/bin/python main_agent.py position add HYPE/USDT 20 70
.venv/bin/python main_agent.py position list
.venv/bin/python main_agent.py profile set 80000 200000
.venv/bin/python main_agent.py profile show
.venv/bin/python main_agent.py check BTC/USDT
.venv/bin/python main_agent.py brief --format markdown --output state/latest-brief.md
.venv/bin/python main_agent.py brief --format json --output state/latest-brief.json
```

Each successful daily brief appends one versioned audit event to
`state/advisor-runs.jsonl`. Markdown and JSON reports include the analysis run
ID and rule version so the final advice can be matched to its input summary.

### Frozen Historical Validation (Read-Only)

The `advisor-v1.1` validation path uses only public Binance BTC/USDT and
ETH/USDT hourly data. It never reads private exchange credentials, manual
positions, live NAV, alerts, or notification state, and it cannot place an
order. Run only these approved commands:

```bash
.venv/bin/python main_agent.py validate fetch --from 2019-01-01 --to latest
.venv/bin/python main_agent.py validate run --dataset latest
.venv/bin/python main_agent.py validate show latest
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python main_agent.py validate diagnose --run latest
/Users/xuchenglang1/Documents/BIBI/.venv/bin/python main_agent.py validate diagnose-show latest
```

Immutable datasets are cached under `state/advisor-validation/datasets/` and
canonical JSON/Markdown evidence is written under
`state/advisor-validation/runs/`. The first fetch can download more than seven
years of hourly BTC and ETH history, so allow for network time and disk space.
Retrospective failure-attribution reports are written only under
`state/advisor-validation/diagnostics/`. Their fixed-horizon markouts and
excursions are hindsight-only evidence; diagnostics never recommend parameter
values or change the frozen advisor behavior.

`PASS` means all six frozen acceptance gates passed; `FAIL` is a valid completed
run with one or more failed gates; `INVALID_DATA` means integrity, causality, or
operational evidence was insufficient. Historical results do not guarantee
future performance. Costs are modeled, no parameter optimization occurs, and
the artifacts are research evidence rather than execution instructions.

The immutable dataset records 60 frozen Binance-wide maintenance hours verified
as synchronously unavailable for BTC/ETH in both public REST history and valid
official archive candles. These hours are never interpolated: decisions and
fills pause, and replay resumes only after every configured lookback is GOOD.
Any unrecognized or symbol-specific gap remains `INVALID_DATA`.

### Phase 2: Scheduled Read-Only Notifications

Phase 2 adds ServerChan delivery and deterministic change alerts. Credentials
are read only from `SERVERCHAN_SENDKEY`; they are never accepted in
`config/agent.yaml`, written to state, or included in notification audit logs.
External news and macro sources remain disabled.

`launchd` is the only supported recurring scheduler for the advisor. Do not
install a cron or crontab entry; use the one-shot `scheduled` commands below for
manual checks and the reviewed plist templates for recurrence.

Run either one-shot mode manually before enabling `launchd`:

```bash
read -s "SERVERCHAN_SENDKEY?ServerChan SendKey: "
export SERVERCHAN_SENDKEY
.venv/bin/python main_agent.py scheduled daily
.venv/bin/python main_agent.py scheduled event
unset SERVERCHAN_SENDKEY
```

The daily mode always sends the 08:00 brief and reuses that same analysis batch
for event detection. Event mode sends only when an action changes, risk rises,
a drawdown/cooldown activates, data quality degrades, or the multi-timeframe
market state changes. Identical event keys are suppressed for 24 hours.

The example launch agents contain no credential values:

- `scripts/com.crypto-advisor.daily.plist.example` runs at 08:00.
- `scripts/com.crypto-advisor.events.plist.example` runs at 00:00, 04:00,
  12:00, 16:00, and 20:00; 08:00 is intentionally omitted.

Replace `__PROJECT_DIR__` with the absolute checkout path before copying the
files to `~/Library/LaunchAgents`. The Mac must use the `Asia/Shanghai` system
timezone so launchd's calendar times match the advisor configuration. A typical
installation is:

```bash
PROJECT_DIR="$(pwd -P)"
mkdir -p "$PROJECT_DIR/logs" "$HOME/Library/LaunchAgents"
sed "s|__PROJECT_DIR__|$PROJECT_DIR|g" scripts/com.crypto-advisor.daily.plist.example \
  > "$HOME/Library/LaunchAgents/com.crypto-advisor.daily.plist"
sed "s|__PROJECT_DIR__|$PROJECT_DIR|g" scripts/com.crypto-advisor.events.plist.example \
  > "$HOME/Library/LaunchAgents/com.crypto-advisor.events.plist"
plutil -lint "$HOME/Library/LaunchAgents/com.crypto-advisor.daily.plist"
plutil -lint "$HOME/Library/LaunchAgents/com.crypto-advisor.events.plist"
```

Supply the key to the GUI launchd session without placing it in a plist or
shell history, then load the two jobs. The GUI launchd environment does not
persist this value reliably across login or reboot, so repeat the interactive
`launchctl setenv` step after each login or restart before relying on scheduled
notifications:

```bash
read -s "SERVERCHAN_SENDKEY?ServerChan SendKey: "
launchctl setenv SERVERCHAN_SENDKEY "$SERVERCHAN_SENDKEY"
unset SERVERCHAN_SENDKEY
launchctl bootstrap "gui/$(id -u)" \
  "$HOME/Library/LaunchAgents/com.crypto-advisor.daily.plist"
launchctl bootstrap "gui/$(id -u)" \
  "$HOME/Library/LaunchAgents/com.crypto-advisor.events.plist"
```

Notification metadata is appended to `state/advisor-notifications.jsonl`.
Payloads, webhook URLs, credentials, and manual portfolio notes are excluded.
A missing key or delivery failure is recorded as a safe status code and never
changes the structured advice or triggers a trade.

## Live Mode

```bash
CQ_DRY_RUN=true python3 main_live.py
```

Live trading defaults to dry-run. API keys are loaded from environment variables
such as `BINANCE_API_KEY` and `BINANCE_API_SECRET`; keys are never stored in
source code or configuration files.

This software is trading infrastructure, not financial advice. Every live order
path requires explicit operator confirmation and the environment kill switch
`CQ_ENABLE_LIVE_TRADING=true`.

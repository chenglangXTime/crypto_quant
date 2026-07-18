# Risk-Only Portfolio Assets Design

**Date:** 2026-07-14
**Status:** Approved design; implementation plan ready
**Rule version target:** `advisor-v1.1`

**Implementation plan:**
`docs/superpowers/plans/2026-07-14-risk-only-portfolio-assets.md`

## 1. Objective

Extend the personal read-only crypto investment advisor so the user's complete
crypto portfolio participates in net asset value, allocation, profit and loss,
drawdown, and risk-limit calculations without expanding the strategy universe.

BTC/USDT and ETH/USDT remain the only strategy symbols. HYPE, AAVE, SUI, SOL,
ORDI, FET, and TRUMP are valuation-only assets. They must never receive market
state analysis, target allocations, buy/add advice, or action-change alerts.

The extension must preserve the existing safety boundary:

- public market data only;
- manual position entry only;
- no private exchange API keys;
- no order placement, signing, cancellation, withdrawal, leverage, or automated
  trading;
- external news and macro information sources remain disabled;
- deterministic code owns valuation, risk, and structured advice.

## 2. Confirmed Personal Policy

The following values replace demonstration defaults for this personal setup:

| Policy | Confirmed value |
|---|---:|
| Maximum BTC or ETH position | 35% of current NAV |
| Maximum total non-USDT crypto exposure | 60% of current NAV |
| Maximum daily drawdown | 5% |
| Maximum operational drawdown | 10% |
| Valuation-only asset additions | Prohibited by the advisor |

"Prohibited" means the advisor cannot recommend an addition. The user may
still record an externally completed manual position so portfolio risk remains
accurate.

The user's lifetime invested capital of USD 80,000 and historical peak value of
USD 200,000 are retrospective profile facts. They do not initialize the
operational drawdown breaker. The first successful full-portfolio valuation
after setup establishes the new operational baseline so the advisor does not
start in a permanent breaker state.

## 3. Confirmed Portfolio Input

The local portfolio state will contain the following user-supplied values:

| Asset | Quantity | Average entry price (USD/USDT) | Role |
|---|---:|---:|---|
| BTC | 0.1 | 79,000 | strategy and valuation |
| HYPE | 20 | 70 | valuation only |
| AAVE | 10 | 93 | valuation only |
| SUI | 1,077 | 1.80 | valuation only |
| SOL | 10 | 95 | valuation only |
| ORDI | 100 | 7 | valuation only |
| FET | 1,142 | 0.25 | valuation only |
| TRUMP | 100 | 65 | valuation only |
| USDT | 9,000 | not applicable | strategy cash |

The open-position cost basis is USD 20,604.10 excluding USDT. This figure is
not lifetime profit and loss and must not be reconciled automatically with the
USD 80,000 lifetime invested-capital figure.

Actual purchase dates were not provided. State must distinguish an optional
user-supplied entry date from the system recording timestamp and must not
invent an entry date.

## 4. Configuration Boundaries

Configuration must separate two concepts explicitly:

1. `strategy_symbols`: exactly BTC/USDT and ETH/USDT.
2. `valuation_assets`: an explicit whitelist of valuation-only symbols and
   their stable public-price identifiers.

The accepted asset identity mapping is:

| Symbol | Asset identity | CoinGecko identifier |
|---|---|---|
| HYPE/USDT | Hyperliquid HYPE | `hyperliquid` |
| AAVE/USDT | Aave | `aave` |
| SUI/USDT | Sui | `sui` |
| SOL/USDT | Solana | `solana` |
| ORDI/USDT | Ordinals | `ordinals` |
| FET/USDT | Fetch.ai / Artificial Superintelligence Alliance | `fetch-ai` |
| TRUMP/USDT | Official Trump | `official-trump` |

The loader must reject:

- a strategy symbol outside BTC/USDT and ETH/USDT;
- a valuation-only asset duplicated in the strategy set;
- duplicate symbols or public-price identifiers;
- missing or empty identifiers;
- unsupported quote currencies;
- credential-like fields in configuration;
- an enabled external-information-source flag.

Position management may accept only the union of configured strategy and
valuation symbols. A `/USDT` suffix alone is not sufficient authorization.

## 5. Architecture and Data Flow

### 5.1 Separate strategy and valuation paths

The strategy data path fetches and validates 1h, 4h, and 1d series only for
BTC/USDT and ETH/USDT. Only those series enter market-state analysis, return
correlation, signal fusion, structured advice, and action alerts.

The valuation data path fetches point-in-time public quotes for every non-zero
manual position. It returns a quote record containing symbol, price, source,
source timestamp, retrieval timestamp, and quality status.

Both paths belong to one analysis run and share one explicit analysis time.
The resulting advice, portfolio valuation, report, and audit event therefore
refer to the same timestamped input batch.

### 5.2 Public quote acquisition

Exchange public spot quotes are preferred when available. CoinGecko is an
independent cross-check or fallback. CoinGecko requests should be batched when
possible to reduce latency and rate-limit exposure.

The system must not infer asset identity from a display name, reuse a price
from an unapproved symbol, or hard-code the user's previously stated dollar
market values as current marks.

### 5.3 Portfolio calculation

Current NAV is:

`USDT cash + sum(position quantity * accepted current mark)`

All strategy and valuation-only assets contribute to:

- current NAV;
- non-USDT crypto allocation;
- per-position allocation;
- open-position unrealized profit and loss;
- daily and operational drawdown;
- enforcement of the 60% total-risk limit.

BTC and ETH target sizing must subtract all existing valuation-only exposure
from the available risk budget. A valuation-only position never receives a
target allocation of its own.

## 6. Quote Quality and Fail-Closed Behavior

A quote older than 30 minutes at analysis time is stale. A quote must also be
finite and strictly positive.

When two fresh sources are available:

- deviation at or below 2% passes the cross-check;
- deviation above 2% is conflicted and cannot be used for a new valuation.

One fresh quote from an approved source may be used. It must be marked as
single-source in the report and audit trail. This is a degraded provenance
signal, not an invented conflict.

If any non-zero position has a missing, stale, invalid, or conflicted quote:

- BTC/ETH market analysis may continue;
- portfolio valuation is unavailable;
- no new NAV snapshot is recorded;
- BTC/ETH advice cannot increase risk exposure;
- the report must identify affected symbols without leaking raw provider
  responses or internal environment data.

The system must not substitute the last known price as a current price. A later
successful run recovers automatically without state deletion.

Stable error codes are stored instead of raw network errors, full URLs, or
response bodies.

## 7. Risk and Advice Semantics

Risk rules remain able to veto strategy output. Strategy logic cannot bypass
portfolio caps, drawdown breakers, cooldowns, or data-quality failures.

The 35% per-position limit applies to each strategy asset. The 60% total limit
includes every non-USDT holding. At or above an applicable limit, the advisor
must not recommend increasing exposure.

The 5% daily breaker and 10% operational breaker use full-portfolio NAV. The
daily boundary is the Asia/Shanghai calendar day, matching the configured
schedule and report timezone. When a breaker is active, only risk-reducing
strategy advice is permitted.

Valuation-only assets:

- have no market state;
- have no strategy confidence;
- have no target position;
- have no buy, add, reduce, or exit recommendation;
- cannot create action-change alerts;
- may create portfolio-level concentration, quote-quality, allocation, or
  drawdown warnings.

## 8. Local State and CLI

Quantities, costs, optional entry dates, recording timestamps, profile facts,
and NAV history are local ignored state. They must not be committed to Git.

State writes must remain atomic. Corrupt state must fail closed and must not be
overwritten automatically.

CLI behavior:

- `check` accepts only BTC/USDT and ETH/USDT;
- `position add`, `position remove`, and `position list` accept only configured
  strategy or valuation symbols;
- position listing labels each asset's role;
- unknown symbols are rejected before state mutation;
- cash remains USDT only.

Personal state initialization occurs only after implementation verification and
before launchd is re-enabled. The initialization must be followed by a readback
and valuation sanity check.

## 9. Daily Brief, Audit, and Notifications

The daily brief adds a portfolio section with:

- total NAV and USDT allocation;
- BTC/ETH core allocation;
- valuation-only allocation;
- quantity, current value, cost basis, unrealized profit and loss, quote source,
  source timestamp, and quote quality for every position;
- current usage of the 35%, 60%, 5%, and 10% limits;
- a visible statement that valuation-only assets do not receive add advice.

Structured symbol advice sections remain BTC/ETH only.

Portfolio-level alert candidates include:

- total non-USDT exposure crossing 60%;
- BTC or ETH crossing 35%;
- quote quality degrading to missing, stale, invalid, or conflicted;
- the 5% daily or 10% operational drawdown breaker activating.

Quality recovery is audited but does not send a recovery notification. Existing
cooldown and deduplication rules continue to apply.

Audits store metadata, normalized values, source names, timestamps, quality
codes, and rule version. They must not store notification credentials, private
API data, raw provider bodies, or notification payloads.

## 10. Testing and Acceptance

### 10.1 Configuration and boundary tests

- strategy symbols remain exactly BTC/ETH;
- asset mappings and whitelists are strict;
- duplicate or unknown identities are rejected;
- valuation-only assets are rejected by `check`;
- no advisor module imports execution or private-account code.

### 10.2 Quote-quality tests

- fresh single source;
- two fresh agreeing sources;
- two fresh conflicting sources;
- missing, stale, zero, negative, NaN, and infinite prices;
- one failed source with a valid fallback;
- stable sanitized failure codes;
- batched quote timestamp consistency.

### 10.3 Portfolio and risk tests

- the confirmed complete portfolio fixture produces deterministic NAV, cost,
  allocation, and unrealized-profit-and-loss values;
- valuation-only exposure consumes the 60% budget;
- an unavailable valuation prohibits increases and skips snapshots;
- 35%, 60%, 5%, and 10% boundaries are exact and deterministic;
- lifetime peak data does not activate the operational breaker;
- first successful full valuation initializes the operational baseline;
- corrupt state fails closed.

### 10.4 Reporting and alert tests

- reports contain valuation details for every holding;
- structured advice contains BTC/ETH only;
- valuation-only assets never produce action changes;
- portfolio quality and breaker events deduplicate correctly;
- notification and audit output pass credential and sensitive-payload scans.

### 10.5 Verification gates

Run targeted tests during implementation. Before integration, run the complete
suite, static checks for touched files, plist validation, diff checks, and a
credential scan.

No launchd task may be re-enabled until:

1. the isolated implementation branch is reviewed;
2. Kimi's main-worktree changes are separately classified;
3. selected changes are integrated without expanding the strategy universe;
4. the merged main branch passes all verification gates;
5. personal state is initialized and read back successfully;
6. installed launchd files point to the reviewed main checkout.

## 11. Isolation and Integration

Codex implementation occurs only on branch `codex/alt-risk-portfolio` in an
independent worktree. Kimi's uncommitted main-worktree changes are not copied,
reset, staged, or committed by this task.

Kimi's experimental approach of adding every held asset to the agent symbol set
is explicitly rejected because it would generate strategy analysis outside the
approved BTC/ETH universe. Any useful Kimi changes must be reviewed at the diff
level and reimplemented or cherry-picked selectively only after both workstreams
are complete.

The two launchd tasks remain unloaded during development and integration.

## 12. Out of Scope

- strategy advice for any asset other than BTC/USDT or ETH/USDT;
- external news, social sentiment, or macro feeds;
- automatic position discovery from an exchange;
- private exchange APIs;
- automatic trading or order preparation;
- leverage, derivatives, staking, lending, or yield products;
- historical backtesting of valuation-only assets;
- debt-repayment planning.

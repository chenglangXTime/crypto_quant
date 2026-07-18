# Crypto Advisor Phase 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. This project is intentionally implemented inline without subagents.

**Goal:** Add secure, read-only ServerChan notifications, deterministic event-change alerts, and macOS launchd scheduling to the personal BTC/ETH advisor.

**Architecture:** The existing advisor remains the only producer of structured advice. A notification layer consumes immutable daily briefs, derives deterministic change events, persists deduplication state, and delivers rendered messages through a `NotificationSink`; delivery and optional information sources cannot alter advice. One-shot CLI commands are scheduled by launchd, with the 08:00 daily run also performing the event check so that one analysis batch is reused.

**Tech Stack:** Python 3.11+, stdlib `zoneinfo`, `urllib`, JSON/JSONL, pytest, Ruff, macOS launchd.

## Global Constraints

- Use only public BTC/USDT and ETH/USDT market data and manually entered positions.
- Never accept private exchange credentials or create, sign, submit, or link to orders.
- Read `SERVERCHAN_SENDKEY` only from the process environment; never persist or log it.
- Use `Asia/Shanghai`; generate the daily brief at 08:00 and event checks every four hours.
- External information sources remain disabled in Phase 2.
- Risk rules and structured advice remain deterministic and authoritative.
- Implement behavior changes test-first and keep generated reports, local datasets, state, logs, and real environment files out of Git.

---

### Task 1: Secure and Normalize the Workspace

**Files:**
- Modify: `.gitignore`
- Create: `.env.example`
- Modify: `crypto_quant/advisor/wechat_push.py`
- Delete: `scripts/test_wechat_push.py`
- Remove locally: generated reports, invalid historical data, and secret-bearing bytecode
- Restore: unrelated `slots=True` removals in 22 tracked Python modules

**Produces:** A clean Phase 1 baseline with no credential literals and no generated Phase 2/3 artifacts eligible for commit.

- [ ] Remove the hard-coded fallback SendKey and require `SERVERCHAN_SENDKEY` at runtime.
- [ ] Remove the direct external push test and secret-bearing bytecode.
- [ ] Restore all unrelated dataclass slot declarations to `HEAD` behavior.
- [ ] Ignore `.env`, `.env.*`, `reports/`, and `datasets/historical/`, while allowing `.env.example`.
- [ ] Scan the complete workspace and reachable Git history for ServerChan credential-shaped literals without printing their values.
- [ ] Run `git diff --check` and the existing advisor tests.

### Task 2: Configuration, Notification, and Safe Delivery

**Files:**
- Modify: `crypto_quant/advisor/config.py`
- Create: `crypto_quant/advisor/notification.py`
- Replace/refactor: `crypto_quant/advisor/wechat_push.py`
- Modify: `config/agent.yaml`
- Test: `tests/test_advisor_config.py`
- Create: `tests/test_advisor_notification.py`

**Interfaces:**
- Produces: `ScheduleConfig`, `NotificationConfig`, `NotificationSink`, `NotificationMessage`, `NotificationResult`, `NullNotificationSink`, and `ServerChanNotificationSink`.

- [ ] Write failing configuration tests for `Asia/Shanghai`, `08:00`, four-hour checks, cooldown validation, ServerChan enablement, and disabled external information sources.
- [ ] Implement strict versioned configuration without accepting credential values in the config file.
- [ ] Write failing tests for environment-only credential loading, bounded UTF-8 payloads, sanitized errors, disabled-channel behavior, and deterministic results.
- [ ] Implement the notification protocol and ServerChan sink with finite timeout, bounded response reads, no raw URL errors, and no response data containing credentials.
- [ ] Run focused config and notification tests plus Ruff on touched files.

### Task 3: Event Changes, Deduplication, and Scheduling

**Files:**
- Create: `crypto_quant/advisor/alerting.py`
- Create: `crypto_quant/advisor/scheduled_runner.py`
- Modify: `main_agent.py`
- Replace/refactor: `scripts/daily_brief_push.py`
- Create: `scripts/com.crypto-advisor.daily.plist.example`
- Create: `scripts/com.crypto-advisor.events.plist.example`
- Create: `tests/test_advisor_alerting.py`
- Create: `tests/test_advisor_scheduled_runner.py`

**Interfaces:**
- Consumes: one `DailyBrief` generated from one market-data batch and a `NotificationSink`.
- Produces: canonical alert snapshots, `AlertEvent` records, persistent deduplication state, and one-shot `scheduled daily` / `scheduled event` CLI flows.

- [ ] Write failing tests for first-run baselining, action changes, risk escalation only, drawdown/cooldown activation, data-quality degradation, and high-timeframe state changes.
- [ ] Implement canonical comparisons using stable reason codes and risk/data-quality severity rankings.
- [ ] Write failing tests for cooldown suppression, rule-version isolation, atomic state replacement, corrupted-state refusal, and delivery failure behavior.
- [ ] Implement deduplication keyed by symbol, event type, new value, reason code, and rule version; persist state only with explicit delivery outcomes.
- [ ] Write failing clock-injected tests proving that the 08:00 daily run reuses its brief for event detection and that other checks run at 00:00, 04:00, 12:00, 16:00, and 20:00.
- [ ] Implement one-shot scheduled commands and launchd templates without embedding environment secrets.
- [ ] Run alerting, scheduling, orchestration, and CLI tests.

### Task 4: Audit, Documentation, and Final Verification

**Files:**
- Modify: `crypto_quant/advisor/audit.py`
- Modify: `crypto_quant/advisor/agent.py` only if a stable public serialization hook is required
- Modify: `README.md`
- Modify: `docs/superpowers/specs/2026-07-13-crypto-investment-advisor-design.md`
- Modify: relevant advisor audit and security tests

**Produces:** Traceable notification attempts, documented local setup, and verified read-only boundaries.

- [ ] Write failing tests for notification audit fields: notification ID, analysis run ID, rule version, event key, channel, timestamp, status, and sanitized error code.
- [ ] Implement append-only notification audit records without storing payloads, portfolio notes, URLs, or credentials.
- [ ] Document environment setup, launchd installation, manual one-shot verification, failure behavior, and key rotation.
- [ ] Add static boundary tests prohibiting execution imports, private exchange credentials, hard-coded notification credentials, and automatic trading entry points.
- [ ] Run targeted Phase 2 tests and one mid-point architecture review.
- [ ] Run the complete test suite, Ruff, `git diff --check`, credential scans, and inspect the final Git diff.
- [ ] After verification, create one reviewed commit and push `main` to `crypto-advisor/main`.

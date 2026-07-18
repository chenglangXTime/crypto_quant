# Advisor v1.1 Failure Attribution Findings

**Review date:** 2026-07-18

**Scope:** retrospective diagnosis only; no `advisor-v1.1` behavior,
configuration, gate, live-state, scheduler, notification, or execution change

## 1. Pinned provenance

- Validation run:
  `9ea2b5a150a6b1bb449d9243df86582338007804499086a02a77b970f790d706`
- Dataset:
  `dc78eff8b4d7b3ffb4e892f5bbea713016e4ab92b9d85ef550a1e90f709cee16`
- Rule version: `advisor-v1.1`
- Config hash:
  `2f0ed3e8b53d2bf747d993b6da04293204264424bb51e21a006cb7d6a38fb3bb`
- Diagnostic:
  `a5fe8e06e08a9f63f5ed9342f9d21e547dfc95814b788e6491fdcffc99deedbe`
- Baseline analytical hash:
  `3d3e94b212bb9bea596da633a201be09f9a3237cb049709ee94421bdedc234ca`
- Episode canonical SHA-256:
  `6f1b9b4f7db08d1e275c1b4f3fd85832182c057c3d60fdf097c3e72f0939afd5`
- Complete diagnostic artifact-set aggregate SHA-256:
  `2e0d2fc20611c06295571b72dffcc6817a93eeef0ee340a3fb43f8adfd68ed27`

Two independent formal diagnostic invocations produced the same diagnostic
ID, JSON, Markdown, latest index, 26 evidence chunks, and aggregate artifact
hash. Baseline parity matched exactly and integrity failures remained empty.

## 2. Frozen gate result

The completed baseline verdict remains `FAIL`. Four gates passed:

- base max drawdown: `0.07419317723697853927987857389`, threshold
  `<= 0.10`;
- stress total return: `0.469942657840293452400713676`, threshold `> 0`;
- unsafe risk increases: `0`, threshold `== 0`;
- eligible half-years: `11`, threshold `>= 8`.

Two gates failed:

- advisor Sharpe `0.6358968758813435252075738496` versus risk-matched
  `0.9474942721991374385963312447`;
- positive eligible half-years `4 / 11 =
  0.3636363636363636363636363636`, threshold `>= 0.60`.

The seven negative eligible windows were `2019-H2`, `2022-H1`, `2022-H2`,
`2023-H1`, `2024-H2`, `2025-H1`, and `2025-H2`. The four positive windows
were `2021-H2`, `2023-H2`, `2024-H1`, and `2026-H1`.

## 3. Episode and fill reconciliation

- Episodes: `73` total, `50` closed and `23` marked open.
- Fills: `88,232`.
- Unique population/fill identities: `88,232`; every fill was assigned once.
- Continuous populations: base `24,579`, stress `24,581`, extreme `24,579`
  fills.
- Independent eligible half-year base populations: `14,493` fills.
- Exact 24h markouts: `88,136` available, `96` unavailable.
- Exact 72h markouts: `88,064` available, `168` unavailable.
- Exact 168h markouts: `87,926` available, `306` unavailable.

Unavailable horizons remained unavailable. No nearest candle, interpolation,
or synthetic observation replaced a missing exact horizon.

The full canonical episode evidence is `105,474,111` bytes. It is retained
losslessly in 26 deterministic zlib chunks with per-chunk size and SHA-256 in
the 25,414-byte main report. The largest chunk is 811,264 bytes. This storage
revision was required because fixed-point serialization expanded exact tiny
Decimals to as many as 3,686 characters per value; scientific notation and
content-addressed chunks preserve the exact Decimal values without raising the
10 MiB report limit or deleting evidence.

## 4. Six fixed evidence families

### Entry timing

Notional-weighted buy 72h markout was negative in five negative windows:
`2019-H2`, `2022-H1`, `2022-H2`, `2024-H2`, and `2025-H1`. It contradicted
that direction in the negative windows `2023-H1` and `2025-H2`.

BTC and ETH independently had negative buy 72h markouts in `2019-H2`,
`2022-H1`, `2022-H2`, and `2024-H2`, so the repeated direction is not a
single-symbol result. The observation is hindsight-only.

### Exit timing

Notional-weighted sell 72h markout was positive, consistent with price
appreciation after reductions, in four negative windows: `2023-H1`,
`2024-H2`, `2025-H1`, and `2025-H2`. It contradicted that direction in
`2019-H2`, `2022-H1`, and `2022-H2`. Evidence occurs in both BTC and ETH,
but it is mixed within some windows and does not prove a counterfactual exit
rule.

### Churn and cost drag

Every eligible window had positive fee-plus-slippage drag. Cost divided by
gross buy notional stayed in a narrow range of approximately `0.00286` to
`0.00305`. Because the drag is present in positive and negative windows and
has little cross-window directional contrast, it is a factual cost burden but
does not independently explain the failed consistency gates.

### Sizing path

Add-after-entry 72h markout repeated the adverse entry direction in
`2019-H2`, `2022-H1`, `2022-H2`, `2024-H2`, and `2025-H1`, with
contradicting evidence in six windows. This is treated as part of the same
transition-timing mechanism as entry timing, not as a separate target-size
proposal.

### Regime exposure

Net PnL attributed to falling and range-bound states was negative in most
negative windows, while positive windows supplied material contradictions.
This is descriptive exposure evidence. It does not isolate a new regime rule
from the timing and risk-control behavior already present.

### Portfolio interaction

Risk-breaker counts were high in several negative windows, including
`2019-H2`, `2022-H2`, `2024-H2`, `2025-H1`, and `2025-H2`. However, the
risk-matched active-return gap was non-negative in four of the seven negative
windows and negative in only `2023-H1`, `2024-H2`, and `2025-H2`.
Correlation-veto, portfolio-cap, and overlap evidence was also mixed.

Because the existing breaker is directly related to the passed drawdown and
unsafe-risk gates, the evidence is insufficient to carry a risk-relaxation
mechanism forward.

## 5. Risk-matched benchmark gap

- Aligned daily observations: `2,109`.
- Advisor average gross exposure: `0.005894954610578673835103409512`.
- Risk-matched average gross exposure: `0.6030449646638185898052969616`.
- Advisor total return: `0.476582541518341213612772983`.
- Risk-matched total return: `12.51273873756918943041195719`.
- Cumulative growth difference:
  `-12.03615619605084821679918421`.

The eligible-window active-return difference was negative in six windows and
positive in five. Among the seven negative advisor windows it was negative in
three and non-negative in four. The large continuous exposure difference is
therefore important context, but it does not by itself justify weakening the
passed risk gates.

## 6. Eligible future mechanism

Exactly one mechanism is eligible for a separate `advisor-v1.2` design:

1. **Allocation-transition timing asymmetry.** Entry/add 72h evidence repeats
   in five negative half-years, includes both BTC and ETH, and is not isolated
   to one fill or maintenance boundary. Positive post-exit 72h evidence
   repeats in four negative half-years and supplies a related, mixed
   exit-timing observation. Supporting and contradicting windows remain
   visible above.

This finding authorizes only a future written design hypothesis. It does not
specify a threshold, allocation, lookback, cooldown, indicator, or any other
parameter value.

No second mechanism qualifies. Churn lacks directional contrast, regime
attribution is not isolated, and risk-breaker/underexposure evidence remains
confounded with the risk gates that already passed.

## 7. Final review disposition

The final Task 11 review covered core replay parity, structured trace
causality, exact markouts, episode/fill reconciliation, baseline parity,
risk-matched timestamp alignment, deterministic artifacts, compactness,
stable redacted errors, package isolation, protected-state immutability, and
absence of parameter optimization.

Review fixes were limited to diagnostic infrastructure:

- source annotations that pass both focused and package-wide mypy;
- exact scientific Decimal representation for episode artifacts;
- deterministic content-addressed evidence chunks when inline evidence would
  exceed the report limit;
- cleanup of a temporary file if an error occurs after temp-file creation.

No `advisor-v1.1` decision, fill, metric, gate, live-state, scheduler, or
notification behavior changed.

A separate `advisor-v1.2` design and pre-registration commit is justified for
the one eligible timing mechanism. No v1.2 replay or strategy modification is
authorized by this report.

# Risk methodology

How the desk measures risk, how each limit is sized and why it exists, how perp funding enters
P&L, how the books are reconciled, and how post-trade results are explained. Numbers refer to
`config/risk_limits.toml`; `make calibrate` (`python -m desk.risk.calibrate`) recomputes the
suggested values from the same inputs and prints them next to the configured ones.

The desk has $10M of capital and four fictional instruments:

| Symbol | What | Multiplier | Reference price | Prior daily vol |
| --- | --- | --- | --- | --- |
| FUTA | index future A | 50 | 5,000 | 2.0% |
| FUTB | index future B, cointegrated with A | 20 | 2,000 | 2.7% |
| PERPX | crypto perpetual, 8-hour funding | 0.01 | 60,000 | 4.0% |
| ETFX | equity ETF (shares) | 1 | 100 | 1.2% |

## 1. Layers of control

1. **Sizing** (strategy): positions are vol-targeted, so risk per strategy is roughly constant in
   dollars and shrinks automatically when volatility rises.
2. **Pre-trade checks** (gateway, every order, `desk/domain/risk/checks.py`): hard limits on the
   order and on the book as if every working order filled.
3. **Kill switch** (gateway, every mark): stops new risk when the desk is losing too much,
   whatever the reason.
4. **Post-trade** (end of day): reconciliation proves the books are right; the analysis explains
   where P&L came from and how far live results are from the backtest.

## 2. Volatility and covariance estimates

Everything uses zero-mean EWMA (RiskMetrics) estimates, `var_t = lam var_{t-1} + (1 - lam) r_t^2`,
with `lam = 0.5^(1/halflife)`.

- **Sampling.** Returns are sampled on a grid, never per tick: 10 simulated seconds for the
  strategies, 30 for the gateway's covariance. One-second mid returns on a tick grid are mostly
  bid/ask bounce and would overstate volatility by a large factor.
- **Scaling.** Per-sample variance is scaled to a day by samples per day (8,640 at 10 s, 2,880 at
  30 s). The market trades around the clock, so a day is 86,400 seconds.
- **Warm-up.** The gateway uses the prior matrix (`desk/domain/priors.py`) until it has 10
  covariance samples; the strategies trade only after 30 samples (5 minutes).
- **Half-lives.** Strategy vol: 60 samples (10 minutes). Gateway covariance: 20 samples
  (10 minutes). Short enough to react inside a 10-minute stress event, long enough that one
  print does not move limits.

## 3. Strategy sizing

- **Spread mean reversion** (FUTA/FUTB): `s = log FUTB - log FUTA`, z-score against an EWMA mean
  and EWMA deviation (30-minute half-lives). Enter at |z| >= 2, flatten at |z| <= 0.5, size
  `min(1, |z|/3)` of the full position. Full leg notional = `$40,000 / sigma_s`, where `sigma_s` is
  the daily vol of the spread's changes (about 1.8% in the normal regime, so about $2.2M a leg).
- **Trend** (PERPX, ETFX): EWMA crossover of log prices (5 and 30 minute half-lives), normalised
  by `sigma * sqrt(30 min)` and clipped to [-1, 1]. Full notional = `$30,000 / sigma_daily`
  per instrument (about $750k of PERPX, $2.5M of ETFX).

Vol targeting is the first risk control. When volatility triples in the stress event, target
positions fall by two thirds before any limit is touched. It also cuts the other way: in the calm
regime (volatility x0.75) positions grow by a third, which is why position limits carry headroom.

Execution: the spread strategy crosses the spread with IOC orders clipped to $1M, which bounds
legging risk (one leg can run at most one clip ahead of its hedge, inside the $2M strategy net
limit). Trend works one passive limit per instrument and keeps it while it is still right, to
keep its queue position.

Two execution rules came out of running more seeds through the full stack:

- **One working order per instrument.** The gateway counts working orders as if they will fill,
  including orders whose cancel is still in flight. A replacement sent in the same decision as
  the cancel of the order it replaces is therefore counted twice: in the stress event a genuine
  reduction was refused as new risk (`VAR_LIMIT`, then `KILL_SWITCH`), the refusals tripped the
  reject-storm breaker, and the blocked book could not de-risk for the rest of the crash. On
  seeds 7 and 11 the desk lost $92k and $141k that way, with 406 and 3,402 breaker rejects. Now
  a stale order is cancelled and its replacement goes out at the next decision, once the venue
  has confirmed the cancel.
- **Conflation.** When the strategy service falls behind the market data stream it still feeds
  every quote to its signals, but acts only on the newest decision. Acting on each stale decision
  in turn fires a burst of orders priced off old quotes, which the per-book rate limit and the
  breaker then stop.

A strategy whose book is blocked by the breaker also stays quiet until the block ends instead of
adding to the storm.

## 4. Pre-trade limits

Checks run in this order and stop at the first failure (cheap and state-free checks first).
"Worst case" means as if every working order on the relevant side filled. An order that only
reduces its own book's position (counting same-side working orders) skips the exposure checks,
so a book that is over a limit after a limit change can always get back inside.

| Check | Limit | Why it exists | How it is sized |
| --- | --- | --- | --- |
| Kill switch | not ARMED: reduce-only | stop adding risk while losing | section 5 |
| Reject-storm breaker | 8 rejects in 10 s blocks the book for 30 s (wall clock) | a client looping on refused orders is broken; protect the gateway and venue | a healthy strategy has near-zero rejects |
| Order rate | 20/s per strategy, 50/s default, 1/s manual (wall clock) | runaway loops, message-rate limits at the venue | 2 decisions/s at 40x replay speed with room |
| Instrument and tick | known symbol, price on the tick grid | malformed orders | static |
| Max order qty | FUTA 20, FUTB 100, PERPX 2,500, ETFX 40,000 | fat-finger quantity | about 2x a full-size position: enough to flip a full position in one order, small enough to stop a typo with an extra zero |
| Stale price | last quote older than 5 simulated s | every check below prices off the last mid | 5 quote intervals |
| Fat-finger band | max(static bps, 8 x one-minute sigma) around the mid | price typos; orders far through the market | below |
| Max order notional | FUTA $4M, FUTB $3M, PERPX $1.5M, ETFX $3M | size typos in instruments with large multipliers (one FUTA contract is $250k) | a few of the $1M clips the strategies send |
| Position | per instrument, desk-wide and per strategy | concentration; liquidity to exit | 2x the calm-regime full-size position |
| Gross notional | $20M desk | model-free backstop when hedges fail | below |
| Net notional | $8M desk, $2M for the spread book | directional exposure; a spread book should be near flat | strategy design |
| Parametric VaR (99%, 1 day) | $300k desk; $150k spread, $200k trend | correlation-aware risk budget | below |

**Fat-finger band.** A fixed band is either too tight in a fast market (it rejects good orders
exactly when the desk needs to trade) or too loose in a quiet one. The band is
`max(static_bps, 8 x sigma_1min)`. For FUTA the static 100 bps binds in normal markets
(8 x one-minute sigma is about 42 bps); when realised volatility triples the band widens to about
150 bps. Market orders are collared at the band edge for the notional check.

**Gross limit as a backstop.** VaR uses correlations, and correlations are exactly what breaks
in a crisis (a hedged spread can lose on both legs). Gross ignores correlation: it is set so that
if every hedge failed and every position lost a 1-day 99% move at once, the loss would be at
most 10% of capital: `G = 0.10 x capital / (2.326 x average daily vol of the book)`. With the
full-size book mix (average vol about 2.1%) that is $20.1M; configured $20M. For a purely
directional book the VaR limit binds long before gross: an equal-weight all-long book reaches the
$300k VaR at about $5.4M of gross under stressed correlations.

**VaR limit.** Pre-trade VaR is parametric, `2.326 x sqrt(e' Sigma e)`, with `e` the signed
notional per instrument after the order (worst case for the order's own instrument) and `Sigma` the
EWMA daily covariance. Parametric because it is incremental and costs microseconds per order;
historical and filtered historical VaR are used offline to check it (section 6). The $300k budget
is 3% of capital. With every strategy at full size the book's VaR is about $149k with normal
correlations and $173k with stressed correlations, so the floor (1.25 x the worse case) is $217k
and the budget leaves room for manual books. Because `Sigma` is a live estimate, the limit tightens
by itself in a volatility spike: in the stress event the same positions carry three times the
VaR and new risk is refused (`VAR_LIMIT` rejects), which is the intended behaviour.

Correlation matters in both directions. The unit tests include the case the limit is designed
for: 12 FUTA hedged with 100 short FUTB carries much less VaR than 12 FUTA plus 100 long FUTB,
although gross is the same.

## 5. Kill switch

- **Drawdown from intraday peak equity >= $100k** (1/3 of the VaR budget): COOLDOWN for 15
  simulated minutes, reduce-only. After the cooldown the peak resets to current equity;
  without the reset the desk would trip again on the next mark, because the drawdown is still
  there.
- **Loss from start-of-day equity >= $200k** (2/3 of the VaR budget): HALTED_DAY, only a person
  can release it. Two thresholds because the questions differ: "is something going wrong fast"
  versus "is the day's risk budget spent".
- Evaluated on every mark (every quote), not only when orders arrive, and every transition is
  persisted with the full state so a restart cannot forget it.
- On a trip, open orders are cancelled; strategies clamp their targets to reduce-only and exit
  with IOC orders 25 bps through the touch. The first version exited passively at the near touch,
  then with IOC at the touch: in the crash neither filled (the market moved before the order
  arrived), and on the same seeded session the desk lost $153k instead of $86k. Exiting is the
  point of the kill switch, so its orders must be able to fill; the 25 bps collar still caps
  slippage and stays inside the fat-finger band.

Whether to flatten at all is a judgment call. Flattening into a crash with spreads three times
wider sells the low; holding keeps the risk that tripped the switch. The desk lets each
strategy's own signal decide (targets are clamped to reduce-only, not forced to zero): the trend
strategy, whose signal flips, exits; the spread strategy may keep a position it still believes
in, but cannot add.

## 6. VaR and expected shortfall estimators

`desk/risk/var.py`, used by the analysis and the VaR backtest:

- **Historical simulation (HS):** the empirical loss quantile of a window of P&L.
- **Filtered historical simulation (FHS):** standardise each return by its one-step-ahead EWMA
  sigma, take the empirical quantile of the standardised shocks, rescale by the sigma forecast
  for the next period. It keeps the fat tails of HS but reacts to a new volatility regime within a
  few observations; plain HS needs the stressed observations to fill 1% of the window first.
- **Expected shortfall:** the average loss beyond the VaR quantile. It sees the size of the tail,
  not just where it starts, which matters for a book that is short optionality (spread trading
  into a dislocation is).
- **Backtest:** exceedances of the one-step forecast, Kupiec proportion-of-failures test.

On the seeded session (479 one-minute observations, 99%): HS has 14 exceedances against 4.8
expected (Kupiec p = 0.0006, rejected), FHS has 8 (p = 0.18). HS also shows the ghost effect: the
stress minute sets its VaR for exactly the length of the window, then vanishes from it.

## 7. Perp funding

Every 8 hours (00:00, 08:00, 16:00 UTC) the perp exchanges funding:
`amount = -position x multiplier x mark x rate`, so longs pay a positive rate and receive a
negative one. The rate is the one published before the settlement (it fixes at the boundary);
the mark is the mid at the settlement instant. The venue simulator settles from its own position
ledger and sends a `FUNDING` report per book; the gateway books it to the position's `funding`
field with a ledger sequence like a fill.

Effect on P&L: funding is paid on notional held across the instant, independent of how long the
position was held. A $750k long PERPX at a 2 bp rate pays $150 at the settlement; at the stress
event's -30 bp the same long would receive $2,250. In the simulator the rate follows the perp's
trend (crowded longs pay more), so a trend-following long systematically pays funding: a carry
cost the backtest does not see, which is why it is its own line in the gap decomposition. Total
P&L is `realized + unrealized - fees + funding`.

## 8. Reconciliation

`python -m desk.recon` reads one consistent snapshot of the database and checks:

1. **Positions:** replays fills (in `ledger_seq` order) and funding through the same functions the
   gateway uses and compares every field of every book (quantity, average price, realized P&L,
   fees, funding, cash flow, last sequence). Equality is exact: money is rounded to the stored
   precision in the domain, so a value read back is the value computed.
2. **Orders:** filled quantity and average price equal each order's fills; FILLED means fully
   filled; NEW, ACKED and REJECTED orders have no fills.
3. **P&L and cash:** at the last snapshot, P&L recomputed from the ledgers up to the snapshot's
   watermark at the snapshot's marks equals the persisted P&L of every book, and equals the cash
   view `cash flow + market value - fees + funding`.
4. **Venue:** the desk's positions equal the venue simulator's own ledger.

Breaks are stored in `recon_breaks`; the runbook has the triage steps.

## 9. Post-trade analysis

- **Implementation shortfall** (Perold) per order against the arrival price (the mid when the
  gateway accepted the order): execution cost `side x (avg fill - arrival) x filled x multiplier`,
  opportunity cost `side x (mid at order end - arrival) x unfilled x multiplier`, plus fees.
  IOC limit orders show a selection effect: they fill when the price came to them and miss when it
  ran away, so their execution cost can be negative while their opportunity cost is positive.
- **P&L attribution:** `total = signal - execution cost - fees + funding`, an identity. Signal P&L
  is what the same trades would have made filled at their arrival mids. Computed on the snapshot
  grid using each snapshot's ledger watermark, so it ties to the persisted P&L at every point.
- **Backtest vs paper:** a vectorised backtest runs the same signal code on the recorded ticks
  (a test checks that its targets equal the live strategies' targets, decision by decision) and
  trades to target at mid, instantly, without fees, latency or limits. The gap is decomposed
  exactly on the one-second grid:
  - tracking outside kill-switch periods: `sum (q_backtest - q_paper) x d(mid) x multiplier`:
    latency, unfilled passive orders, the no-trade band, clipping, rounding, risk rejects;
  - tracking during kill-switch periods: the same, while the desk was reduce-only;
  - execution against the mid at the fill instant (spread and depth);
  - fees; funding (the backtest ignores it).

## 10. Model limitations

- The covariance is a single EWMA; a regime-switching or DCC model would separate short- and
  long-run correlation. The stress event is scheduled, so the calibration shows behaviour in one
  kind of crisis, not a distribution of them.
- Depth beyond the top of book is synthetic (fixed shape), so market impact for large orders is
  stylised; queue position assumes FIFO and no hidden liquidity.
- Parametric VaR assumes normal returns for the pre-trade check; FHS and ES in the analysis are
  the check on that assumption.
- A day is 24 hours for every instrument, including the index futures.

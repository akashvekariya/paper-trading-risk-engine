# paper-trading-desk

A risk-gated paper-trading desk: a small, event-driven trading stack run the way a prop desk runs
strategies against a live market, except the market is simulated. Two strategies trade four
fictional instruments; every order passes pre-trade risk checks; an intraday drawdown kill
switch stops new risk; and after the session the desk can show where its P&L came from, prove
its books tie out, and explain the gap between what it did and what the backtest said it would
do.

Everything runs locally with `docker compose`, deterministically from a seed.

## What is in it

- **A synthetic market** with calm/normal regimes, correlated shocks, a cointegrated pair of
  index futures, a crypto perp with 8-hour funding, an ETF, spreads that widen with volatility,
  and a scheduled stress event (melt-up, opening gap, front-loaded crash, correlation spike,
  basis dislocation, negative funding).
- **Two vol-targeted strategies**: FUTA/FUTB spread mean reversion and EWMA-crossover trend on
  PERPX and ETFX.
- **An order gateway** (FastAPI) with twelve pre-trade checks written as pure functions, an
  explicit order state machine, idempotent client order ids, a drawdown kill switch with a
  cooldown, a reject-storm breaker, and everything persisted with its reason.
- **An exchange simulator** with latency, partial fills, a FIFO queue model for passive orders,
  fees and perp funding settlements.
- **Reconciliation and post-trade analysis**: positions rebuilt from fills, P&L and cash tie-out,
  a venue position check; implementation shortfall, P&L attribution, a vectorised backtest of the
  same signals and an exact backtest-vs-paper gap decomposition; HS vs FHS VaR backtest.
- **Observability**: structured JSON logs, a provisioned Grafana dashboard over Postgres and a
  drawdown alert.

## Architecture

```mermaid
flowchart LR
    subgraph sim[Simulated market]
        MS[marketsim<br/>seeded model]
    end
    subgraph bus[Redis Streams]
        T[(md.ticks)]
        RQ[(venue.requests)]
        RP[(venue.reports)]
    end
    MS -- quotes --> T
    T --> ST[strategy<br/>MR spread + trend]
    T --> GW
    T --> EX[exchange<br/>latency, queue, fees, funding]
    T --> REC[recorder]
    ST -- "HTTP orders, cancels<br/>(idempotent ids)" --> GW[gateway<br/>FastAPI + pre-trade risk<br/>state machine, kill switch]
    GW -- accepted orders, cancels --> RQ --> EX
    EX -- acks, fills, cancels, funding --> RP --> GW
    GW --> PG[(Postgres<br/>system of record)]
    REC --> PG
    PG --> GF[Grafana<br/>dashboard + alert]
    PG --> RC[recon + analysis]
    EX -. own book .-> RD[(Redis venue state)]
```

| Service | What it does |
| --- | --- |
| `marketsim` | Steps the seeded model and publishes quotes at `SIM_SPEED` simulated seconds per wall second; runs one session and exits |
| `strategy` | Decides every 10 simulated seconds on an epoch-aligned grid; talks to the gateway over HTTP |
| `gateway` | Order entry, pre-trade risk, order state, positions, P&L, kill switch, snapshots |
| `exchange` | Venue simulator: matching, queue position, fees, funding; keeps its own book in Redis |
| `recorder` | Writes every quote to Postgres for analysis and backtests |
| `migrate` | One-shot `alembic upgrade head` before anything else starts |
| `postgres`, `redis`, `grafana` | Storage, transport, dashboards |
| profiles `insight`, `load`, `notebook`, `tools` | Redis Insight, k6, JupyterLab, reconciliation container |

All Python services share one image (`python:3.12-slim` + uv, about 290 MB). Every published port
is bound to 127.0.0.1.

## Quickstart

Requirements: Docker with Compose v2, and [uv](https://docs.astral.sh/uv/) for running tests and
tools on the host.

```bash
make up          # builds the image, starts the desk and a 9-hour seeded session at 10x
```

Then open Grafana at **http://127.0.0.1:13000** (user `admin`, password from `.env`, which
`make up` creates from `.env.example`; dev-only) and the "Desk overview" dashboard. The gateway's
OpenAPI page is at http://127.0.0.1:18000/docs. The stress event starts 50 simulated minutes in
(5 wall minutes at the default speed).

```bash
make install     # local .venv (dev + analysis groups)
make test        # unit, property and API tests with coverage
make it          # integration test: separate compose project, 30-minute session at 40x
make recon       # end-of-day reconciliation against the running stack
make analysis    # post-trade report (JSON) from the running stack
make figures     # same, and write PNGs to docs/figures
make load        # k6 load test against the gateway (pulls grafana/k6 once)
make calibrate   # suggested limits vs configured limits
make down        # stop and delete volumes
```

Faster session: `SIM_SPEED=30 make up`. No Docker at all:
`uv run python -m desk.replay --minutes 90` runs the same model, venue, gateway service and
strategies in-process (about a second per simulated half hour), and
`uv run python -m desk.analysis --replay-minutes 90` analyses it.

Bruno collection: `bruno/` (open it in Bruno, or `npx @usebruno/cli run --env local` in that
folder). It places an order, retries it idempotently, triggers every kind of risk reject, cancels,
switches the kill switch on and off, and reads positions.

## Risk controls

Full methodology, with how each number is sized: [docs/risk-methodology.md](docs/risk-methodology.md).

| Layer | Controls |
| --- | --- |
| Sizing | EWMA vol targeting (positions shrink as volatility rises) |
| Per order | max qty, max notional, vol-scaled fat-finger band, stale-price guard, instrument and tick checks |
| Per book, worst case with working orders | position (strategy and desk), gross, net, parametric VaR with an EWMA covariance |
| Behaviour | per-strategy order rate limit, reject-storm breaker, idempotent client order ids |
| Desk | drawdown kill switch with cooldown and peak reset, daily loss halt, manual engage/release |
| After the fact | reconciliation (positions, orders, P&L, cash, venue), shortfall, attribution, backtest gap, VaR backtest |

## Results: one seeded session

Seed 42, nine simulated hours (07:30 to 16:30 UTC) run through the full compose stack at 30x;
stress event 08:20 to 08:30. Figures and `summary.json` come from `make figures`; they are
regenerated from the database, not drawn by hand.

| | |
| --- | --- |
| Orders / fills | 1,278 / 849 |
| Risk rejects | 3 (2 `VAR_LIMIT` while volatility was spiking, 1 `NET_EXPOSURE` while legging into the spread) |
| Funding settlements | 2 (08:00 and 16:00), +$414: the trend book was short the perp and received |
| Kill switch | tripped at 08:20:30, 30 seconds into the stress event, drawdown $100.2k; re-armed after the 15-minute cooldown at 08:35:30 |
| Desk P&L | -$55.1k (spread -$17.8k, trend -$37.3k) |
| Reconciliation | clean: positions, 1,278 orders, P&L at the last snapshot, cash view and the venue's ledger all tie out |

![market](docs/figures/market.png)

**Kill switch.** The opening gap of the stress event (perp -3%, index futures -1.2%) hit a desk
that was long the melt-up. The switch tripped on the next marks, open orders were cancelled,
and the strategies cut risk with IOC orders 25 bps through the touch. An earlier version exited
passively, then with IOCs at the touch; neither filled in a falling market and, on the same seed,
the desk lost $153k instead of $86k in a 30-minute test session. That change is in the
methodology.

![drawdown and kill switch](docs/figures/drawdown_kill_switch.png)

**P&L attribution.** `total = signal - execution cost - fees + funding`, exact at every snapshot.
Signal (trades valued at their arrival mids) explains almost all of the loss: -$52.5k. Execution
against arrival is slightly positive (+$0.6k) because passive fills land below the arrival mid,
fees cost $3.6k and funding paid the desk $0.4k.

![P&L attribution](docs/figures/pnl_attribution.png)

**Implementation shortfall** (bps of arrival notional, positive = cost). The spread strategy's
IOCs cost 0.43 bps all-in with a 62% fill rate. The trend strategy's passive orders cost 2.6 bps,
almost all of it opportunity cost: 45% of the quantity never filled, mostly when the price ran
away. The eight de-risking IOCs under the kill switch cost 9.2 bps, the price of getting out.

![implementation shortfall](docs/figures/implementation_shortfall.png)

**Backtest vs paper.** The vectorised backtest (same signal code, same recorded ticks, trades at
mid, no costs, latency or limits) lost $7.2k; the desk lost $55.2k. The $48.1k gap splits
exactly into: position tracking outside the kill switch $27.6k (unfilled passive orders, the
no-trade band, clipping, latency), tracking while the kill switch held the desk reduce-only
$11.0k, execution against the mid at the fill instant $6.3k, fees $3.6k, and funding the
backtest ignores (-$0.4k). The two views of execution disagree on purpose: passive fills look
cheap against the arrival mid and expensive against the mid when they fill, which is adverse
selection. The paper P&L recomputed on the tick grid differs from the desk's own P&L by $156.

![backtest vs paper](docs/figures/backtest_vs_paper.png)

**VaR backtest** on 479 one-minute desk P&L observations at 99% (4.8 exceedances expected).
Historical simulation (60-minute window): 14 exceedances, Kupiec p = 0.0006, rejected. Filtered
historical simulation: 7 exceedances, p = 0.34. The chart shows why: HS keeps the stress minute
in its window for exactly an hour and then drops it (the ghost effect), while FHS rescales to the
current volatility and decays smoothly.

![VaR backtest](docs/figures/var_backtest.png)

**Load test** (k6, `make load`, Docker Desktop on a laptop; each iteration places a 1-share order
and cancels it). The risk decision itself takes about 0.3 ms per order in-process; throughput is
bound by Postgres commit latency.

| Orders/s (requests/s with cancels) | place p50 | p95 | p99 | errors |
| --- | --- | --- | --- | --- |
| 50 (100) | 9.9 ms | 329 ms | 674 ms | 0 |
| 100 (200) | 65 ms | 1.0 s | 1.8 s | 0 |
| 100 (200), `synchronous_commit=off` (a) | 14 ms | 150 ms | 252 ms | 0 |

(a) Diagnostic run, made before venue-report status writes also moved out of the lock; it showed
the bottleneck was commit latency (fsync), not Python.

Before the gateway's database writes were moved out of its lock (ADR 0005), 100 orders/s ran at
a 262 ms median.


## Engineering

- **Layout:** one package, `src/desk/`, with a subpackage per service (`marketsim`, `strategy`,
  `gateway`, `exchange`, `recorder`, `recon`, `analysis`) and a shared, I/O-free `domain/`
  (pydantic models, the order state machine, positions and P&L, the risk checks, the kill switch).
  Modules stay under about 400 lines.
- **Tests:** pytest, written test-first for the domain. Hypothesis properties: positions equal the
  sum of fills, P&L conservation (accounting view equals cash view), no event sequence drives an
  order into an illegal state, client order ids book each order once, the rate limiter never
  admits more than its cap, the kill switch is never armed with a breached drawdown. API tests
  through FastAPI's `TestClient`. A deterministic in-process replay test. An integration test
  (`-m integration`) that brings up its own compose project and ties a seeded session out.
- **Tooling:** uv with a lock file and pinned versions, ruff (lint and format), mypy (strict on
  `desk.domain` and `desk.risk`), pre-commit hooks that run from the project venv, a Makefile, and
  a GitHub Actions workflow (`.github/workflows/ci.yml`) for lint, types, unit tests with a
  coverage gate, and the integration test.
- **Persistence:** SQLAlchemy Core on asyncpg, Alembic migrations (`alembic check` passes:
  models and migrations agree).
- **Decisions:** [docs/adr/](docs/adr/) (Redis Streams, pure risk functions, Postgres as the
  source of truth, simulated time, the single-writer gateway). Operations:
  [docs/runbook.md](docs/runbook.md) (kill switch, crash recovery, reconciliation breaks).

## Next questions

1. **Group commit for status updates.** Order throughput on Docker Desktop is bound by Postgres
   commit latency, not by the risk checks (about 0.3 ms per order in-process). Batching venue
   reports into one transaction per consumer read would raise the ceiling without giving up
   durability.
2. **Sharded gateways with allocated limits.** One gateway per strategy group, each owning a
   slice of the desk's gross, net and VaR budget, with a coordinator that reallocates unused
   budget intraday.
3. **Better covariance.** Replace the single EWMA with a two-speed or DCC estimator and compare
   pre-trade VaR breaches against FHS on the same sessions; add a stressed-VaR add-on that blends
   in the stress-regime correlation matrix.
4. **Execution tactics as an experiment.** The shortfall numbers say passive trend orders miss
   fills in fast markets and IOCs at the touch miss in crashes. Add a simple adaptive tactic
   (passive, then cross after N seconds or K bps of adverse move) and measure the change in the
   gap decomposition across many seeds.
5. **Distributions, not one path.** Run the replay over a few hundred seeds and stress shapes to
   get distributions of drawdown, kill-switch trips and the backtest gap, and set the drawdown
   limit as a quantile instead of a fraction of VaR.

## About the author

_Placeholder for the owner to fill in._

## License

MIT. See [LICENSE](LICENSE).

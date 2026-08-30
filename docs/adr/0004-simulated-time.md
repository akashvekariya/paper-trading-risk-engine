# ADR 0004: Simulated time, a fixed decision grid and determinism

Status: accepted

## Context

The market runs faster than real time (10x to 40x), funding settles every 8 simulated hours,
the kill-switch cooldown is in market time, and the backtest must sample exactly the instants
the live strategies saw.

## Decision

- Market time is the timestamp on each quote. The market simulator is a pure, seeded model; the
  service only paces it (`speed` simulated seconds per wall second).
- Things that belong to the market use simulated time: quote staleness, the kill-switch
  cooldown, funding settlements, venue latency, snapshots every 10 simulated seconds. Things
  that protect infrastructure use wall time: the order rate limit and the reject-storm breaker.
- Strategies decide on a fixed grid (every 10 simulated seconds, aligned to the epoch) once all
  instruments have a quote for that instant, so a restarted strategy service and the vectorised
  backtest sample the same instants. Client order ids are derived from strategy, symbol and
  decision time, so a replayed decision maps to the same order.
- The venue makes a request live on the first quote at or after arrival plus latency.

## Consequences

- The quote path is fully deterministic for a seed; trading is deterministic up to wall-clock
  scheduling. The in-process replay (`desk.replay`) is fully deterministic and runs a 30-minute
  session in about a second.
- Grafana plots wall-clock time (when rows were written) so dashboards follow a live session;
  every row also has the simulated timestamp for analysis.

## Alternatives considered

- A central clock service broadcasting ticks of time: cleaner in theory, one more service and
  one more failure mode in practice.
- Running everything as fast as possible: services would drift apart in market time and the
  venue would match orders against quotes the strategy never saw.

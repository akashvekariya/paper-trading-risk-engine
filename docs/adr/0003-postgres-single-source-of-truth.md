# ADR 0003: Postgres is the single source of truth

Status: accepted

## Context

Orders, fills, positions, funding, P&L snapshots, risk decisions and kill-switch events must
survive restarts, tie out against each other, and feed Grafana and the post-trade analysis.

## Decision

All desk state is in Postgres; Redis holds only messages in flight and the venue simulator's
own book. The schema is managed by Alembic (`migrations/`, run by the one-shot `migrate`
service before anything else starts). Every state change the gateway makes is one transaction:
an order with its risk decision and audit events; a fill with its order update, position and
event; a funding payment with its position. Fills and funding payments carry a desk-wide
`ledger_seq` assigned by the gateway, and every P&L snapshot records the highest sequence it
includes. Money and prices are `NUMERIC`, never float, and the domain rounds money to the
stored precision so a value read back equals the value computed.

## Consequences

- Recovery after a crash is a replay from the database: positions, open orders, the ledger
  sequence and the kill-switch state are reloaded on start.
- End-of-day reconciliation can rebuild positions from the fill log with the same functions the
  gateway uses and expect exact equality, and can recompute any snapshot at its watermark.
- Grafana reads the database directly with a read-only role; there is no metrics pipeline to
  keep in sync (and no Prometheus container).
- Write latency is commit latency. On Docker Desktop that is what limits order throughput (see
  the README's load test numbers); group commit of status updates is the next step.

## Alternatives considered

- Event sourcing with the stream as the record and Postgres as a projection: elegant replays,
  but the stream would need durable retention (Kafka-class) and every query becomes a
  projection to maintain.
- A time-series database for snapshots: better compression and downsampling, but a second
  store to reconcile against for a few hundred thousand rows per session.

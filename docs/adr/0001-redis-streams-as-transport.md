# ADR 0001: Redis Streams as the message transport

Status: accepted

## Context

Five services exchange three kinds of message: market data (about 4 per simulated second, up
to a few hundred per wall second at high replay speed), order requests to the venue, and
execution reports back. Consumers must be able to restart and resume where they stopped,
process messages in order per stream, and the whole thing has to run on a laptop next to other
containers.

## Decision

Use Redis Streams with consumer groups (`md.ticks`, `venue.requests`, `venue.reports`).
Every consumer acks an entry only after handling it, replays its own pending entries on start,
and parks a message whose handler raises in a `dlq.<stream>` stream instead of wedging.
Redis runs without persistence: it is transport, not a system of record.

## Consequences

- One small container (about 40 MB) gives ordered, replayable, at-least-once delivery with
  per-consumer offsets, and Redis Insight can inspect the streams during a session.
- At-least-once means every handler is idempotent: fills de-duplicate on `exec_id`, funding
  on `funding_id`, re-sent orders on `order_id` at the venue, replayed acks are refused by the
  order state machine.
- Losing Redis loses in-flight messages. Recovery is from Postgres (see ADR 0003 and the
  runbook): the gateway re-sends unacknowledged orders and reconciliation flags anything that
  diverged.

## Alternatives considered

- Kafka or Redpanda: the right answer for a real desk (retention, partitions, replay from any
  offset), but a JVM or a much larger container for a three-stream laptop project.
- NATS JetStream: comparable semantics and small, but less familiar tooling than Redis and no
  second use (Redis also holds the venue's own state).
- Postgres LISTEN/NOTIFY or an outbox table polled by consumers: fewer moving parts, but no
  consumer groups and notification payload limits; market data at replay speed would load the
  database that also serves the risk checks.

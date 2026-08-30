# ADR 0005: Single-writer gateway with an in-memory critical section

Status: accepted

## Context

Pre-trade checks are check-then-act: two concurrent orders must not both pass a position limit
that only one of them fits. Positions change with fills arriving concurrently from the venue.

## Decision

One gateway process is the only writer of order and position state. Inside it, one asyncio
lock covers the risk decision and the reservation of the order's exposure in memory (working
orders count toward limits as if filled). Database writes for new orders, cancel requests,
acks, venue cancels and rejects happen after the lock is released; fills and funding are
written under the lock because they take the next ledger sequence and move positions. The
`orders` table is only updated to a higher `version`, so a write that lands late cannot
overwrite a newer state. A failed write rolls the in-memory reservation back.

## Consequences

- No lost updates and no cross-process races by construction; concurrent orders always see
  each other's reservations.
- Throughput is bounded by one Python process and by commit latency, not by lock contention:
  the domain work is about 0.3 ms per order, the measured ceiling on Docker Desktop is set by
  Postgres commits.
- Scaling out means sharding books across gateways (each strategy or account owned by one
  gateway) with desk-wide limits allocated per shard, which is how prop desks usually do it.

## Alternatives considered

- Row locks in Postgres (`SELECT ... FOR UPDATE` on positions): correct across processes, but
  every check becomes a round trip and desk-wide gross/net/VaR need a lock on everything.
- Optimistic concurrency on a desk-level version row: retries under load exactly when the
  desk is busiest.

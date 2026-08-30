# ADR 0002: Pre-trade risk checks are pure functions

Status: accepted

## Context

Risk checks are the part of the desk where a bug costs the most and where reviewers (risk
managers, auditors) need to see exactly what was decided and why. They also need to run in
more than one place: the live gateway, the in-process replay, and what-if analysis.

## Decision

Each check is a function `(order view, RiskContext, RiskLimits) -> CheckResult` with no I/O, no
clock and no globals (`desk/domain/risk/checks.py`). The gateway builds a frozen `RiskContext`
snapshot (quotes, covariance, books with working orders, kill-switch, breaker and rate-limit
state, simulated and wall time) under its lock and calls `evaluate`, which runs the checks in a
fixed order and stops at the first failure. Stateful controls (kill switch, reject-storm breaker,
rate limiter) are also pure transitions over immutable state objects.

## Consequences

- Every limit has unit tests, and the kill switch, breaker and rate limiter have property
  tests (for example: the kill switch is never ARMED with a breached drawdown).
- The decision and the metrics of every executed check go to `risk_events`, so each reject
  can be explained after the fact from data, not logs.
- The same code runs in `desk.replay`, which is how the stress scenario and the limits were
  calibrated against each other.
- The gateway must keep the context cheap to build; it does (around 0.3 ms per order
  in-process including the decision).

## Alternatives considered

- Checks as methods on a stateful risk manager that reads the database: simpler to start, but
  untestable without fixtures and impossible to reuse in a replay.
- A rules engine or DSL: more flexible for non-programmers, but a second language to review and
  no type checking. The limits themselves are already data (`config/risk_limits.toml`).

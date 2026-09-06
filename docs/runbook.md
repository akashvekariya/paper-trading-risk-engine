# Runbook

Operational procedures for the paper trading risk engine. Commands assume the repo root and a running
stack (`make up`). The gateway API is on `http://127.0.0.1:18000` (OpenAPI at `/docs`), Grafana on
`http://127.0.0.1:13000` (dashboard "Paper Trading Risk Engine").

## 1. Kill switch

### States

| State | Entered when | New risk | Leaves when |
| --- | --- | --- | --- |
| `ARMED` | normal | allowed | a trigger below fires |
| `COOLDOWN` | intraday drawdown from peak equity >= `drawdown_limit` (100k) | refused | `cooldown_s` (15 simulated min) passes; the peak is reset to current equity |
| `HALTED_DAY` | loss from start-of-day equity >= `daily_loss_limit` (200k) | refused | a person releases it, or a new trading day starts |
| `MANUAL` | an operator engages it | refused | a person releases it |

While not `ARMED`, only orders that reduce the order's own book pass (reduce-only, counting
working orders on the same side). On every transition into a halted state the gateway requests
a cancel for every open order. The strategies see the state on each decision, clamp their
targets to reduce-only, and exit with IOC orders 25 bps through the touch (a passive exit in a
falling market does not fill).

A Grafana alert fires at 75% of the drawdown limit, before the switch trips.

### Check

```bash
curl -s 127.0.0.1:18000/risk/killswitch | jq
curl -s 127.0.0.1:18000/pnl | jq '{equity, peak_equity, drawdown, kill_switch}'
```

History: Grafana panel "Kill-switch events", or

```sql
SELECT sim_ts, from_status, to_status, trigger, round(drawdown) AS dd, detail
FROM kill_switch_events ORDER BY id;
```

### Engage and release

```bash
curl -s -X POST 127.0.0.1:18000/risk/killswitch -H 'content-type: application/json' \
     -d '{"action": "engage", "reason": "venue issue, investigating"}'
curl -s -X POST 127.0.0.1:18000/risk/killswitch -H 'content-type: application/json' \
     -d '{"action": "release", "reason": "checked positions and recon, resuming"}'
```

Release resets the drawdown peak to current equity. Before releasing a `HALTED_DAY` or a manual
halt: check positions (`/positions`), run reconciliation (section 3), and make sure the cause is
understood. Releasing because the market bounced is not a reason.

## 2. Recovery after a crash

Postgres is the system of record; Redis carries messages and the venue simulator's own book.
Every consumer acks a message only after handling it and replays its pending messages on start,
and every handler is idempotent, so the default recovery for any service is: restart it.

### Gateway

`restart: unless-stopped` brings it back. On start it reloads from Postgres:

- positions, open orders and the ledger sequence;
- the last kill-switch state (with the peak equity raised to the last snapshot's peak, so a
  restart cannot understate the drawdown);
- orders still in `NEW` (persisted but maybe never sent) are re-sent to the venue, which
  ignores order ids it has already seen.

Then it resumes its consumer groups: pending execution reports are re-applied (duplicate fills
are dropped on `exec_id`, a replayed ack is refused by the order state machine and logged as
`illegal_transition_refused`, which is expected after a restart). If a background consumer
dies, the gateway exits on purpose (crash-only) so the orchestrator restarts it clean.

Check: `docker compose logs gateway | grep gateway_state_loaded` shows what was reloaded, then
run reconciliation.

### Exchange simulator

Its state (resting orders, in-flight requests, positions for funding, ids already received)
is saved in Redis (`venue:state`, `venue:seen`) after every change and reloaded on start.

### Redis lost (container recreated)

In-flight messages and the venue's book are gone. Procedure:

1. Engage the kill switch.
2. Restart `exchange`, `gateway`, `strategy`, `recorder` (`docker compose restart ...`).
3. Orders the gateway still shows open were resting at a venue that no longer has them: cancel
   them (`/orders?open=true`, then `POST /orders/{id}/cancel`); the venue answers
   `CANCEL_REJECTED` for orders it does not know, and they can be closed out at end of day.
4. Run reconciliation, including the venue check, and release the kill switch.

### Strategy

Its signal state is in memory and re-warms in 5 simulated minutes (30 samples). Orders it sends
after a restart use deterministic client order ids, so a decision replayed from pending ticks
cannot double-book.

## 3. Reconciliation breaks

Run it any time; it reads one consistent snapshot (`REPEATABLE READ`):

```bash
make recon                     # in the tools container; exit code 1 on breaks
uv run python -m desk.recon    # same, from the host
```

Results are stored in `recon_runs` and `recon_breaks`.

| Kind | Meaning | First checks |
| --- | --- | --- |
| `POSITION` | a field of `positions` differs from the fill and funding ledgers replayed through the gateway's own position functions | Was a row edited by hand? Was a fill written without its position update (should be impossible: same transaction)? Compare `last_ledger_seq` with `max(ledger_seq)` for the book. |
| `ORDER` | an order's filled quantity, average price or status disagrees with its fills | Look at `order_events` for the order (ordered by `version`). Illegal transitions are refused and logged, so a break here means a write was lost or edited. |
| `PNL` | the last snapshot's P&L differs from P&L recomputed at its ledger watermark and marks | Usually a snapshot written while a fill committed out of order; check `pnl_snapshots.ledger_seq` against `fills`. |
| `CASH` | accounting P&L (realized + unrealized - fees + funding) differs from cash flow + market value - fees + funding | Precision or a fee/funding sign error. The first run of this job found exactly that: realized P&L had more decimals than `NUMERIC(28,10)` stores; money is now rounded to storage precision in the domain. |
| `VENUE` | the desk's position differs from the venue's own ledger | A fill report was lost between venue and gateway (check `dlq.venue.reports` and the gateway consumer group's pending list with `XPENDING venue.reports gateway`). |

Triage: never "fix" a break by editing `positions`. Find the missing or extra event, repair the
ledger (the fills or funding table), then rebuild positions from the ledger and rerun recon.

## 4. Reject storms and other rejects

A book that gets 8 rejects in 10 s is blocked for 30 s (`REJECT_STORM`). It means the client is
looping on refused orders; the desk's own strategies back off for the blocked period. Look at the
reasons first:

```bash
curl -s '127.0.0.1:18000/risk/events?limit=50' | jq '.[] | {strategy_id, reason, detail}'
```

A storm of `VAR_LIMIT` or `KILL_SWITCH` rejects on orders that look like reductions usually means
the client stacked a replacement on an order whose cancel was still in flight (the gateway counts
both). The strategies avoid this by keeping one working order per instrument.

`STALE_PRICE` means the instrument's last quote is older than `max_quote_age_s` (5 simulated
seconds): check the market simulator and the `gateway-md` consumer group lag
(`XINFO GROUPS md.ticks`). `VAR_LIMIT` rejects in a volatile market are the limit working:
the covariance estimate rises and new risk is refused.

## 5. Useful commands

```bash
docker compose ps                                  # health of every service
docker compose logs -f gateway strategy            # structured JSON logs
docker compose --profile insight up -d redisinsight # Redis Insight on 127.0.0.1:15540;
                                                   # add a database: host redis, port 6379
uv run python scripts/check_grafana.py             # datasource, dashboard, alert, every panel query
redis-cli -p 16379 XINFO GROUPS venue.reports      # consumer lag and pending
```

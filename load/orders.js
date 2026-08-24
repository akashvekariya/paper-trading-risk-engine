// k6 load test for the gateway: order entry throughput and latency through the full
// pre-trade risk path (12 checks under one lock, one Postgres transaction per order).
//
//   make load                      (docker compose --profile load run --rm k6)
//   LOAD_RATE=100 LOAD_DURATION=60s make load
//
// Default 50 orders/s (100 requests/s with the cancels). On Docker Desktop the gateway is bound
// by Postgres commit latency (fsync), not by the risk checks: see README, "Load test".
//
// Orders are 1-share passive ETFX bids 50 bps under the touch, spread over ten load-test
// books so the per-book rate limit (50/s) is not what is being measured. Each accepted order is
// cancelled straight away, so the load leaves no positions behind.

import http from "k6/http";
import { check } from "k6";
import { Trend } from "k6/metrics";

const BASE = __ENV.GATEWAY_URL || "http://127.0.0.1:18000";
const RATE = Number(__ENV.LOAD_RATE || 50);
const HEADERS = { "Content-Type": "application/json" };
const placeLatency = new Trend("place_latency", true);

export const options = {
  scenarios: {
    orders: {
      executor: "constant-arrival-rate",
      rate: RATE,
      timeUnit: "1s",
      duration: __ENV.LOAD_DURATION || "30s",
      preAllocatedVUs: 20,
      maxVUs: 200,
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"],
    "http_req_duration{name:place}": ["p(50)<50", "p(95)<500"],
    checks: ["rate>0.99"],
  },
  summaryTrendStats: ["avg", "med", "p(90)", "p(95)", "p(99)", "max"],
};

export function setup() {
  const quotes = http.get(`${BASE}/marketdata`).json();
  const etfx = quotes.find((q) => q.symbol === "ETFX");
  if (!etfx) throw new Error("no ETFX quote: is the market simulator running?");
  return { price: (Number(etfx.bid) * 0.995).toFixed(2) };
}

export default function (data) {
  const book = `loadtest-${__VU % 10}`;
  const body = JSON.stringify({
    client_order_id: `k6-${__VU}-${__ITER}-${Date.now()}`,
    strategy_id: book,
    symbol: "ETFX",
    side: "BUY",
    qty: 1,
    order_type: "LIMIT",
    limit_price: data.price,
    tif: "GTC",
  });
  const res = http.post(`${BASE}/orders`, body, { headers: HEADERS, tags: { name: "place" } });
  placeLatency.add(res.timings.duration);
  const accepted = check(res, {
    "201 created": (r) => r.status === 201,
    "risk accepted": (r) => r.json("status") === "NEW",
  });
  if (accepted) {
    const cancel = http.post(`${BASE}/orders/${res.json("order_id")}/cancel`, null, {
      tags: { name: "cancel" },
    });
    check(cancel, { "cancel 202": (r) => r.status === 202 });
  }
}

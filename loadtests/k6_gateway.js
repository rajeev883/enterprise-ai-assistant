// Sends requests to the gateway at a steady rate and reports latency, the time
// the gateway added, and the success rate.
//
// Settings, as environment variables:
//   RATE             requests per second (50)
//   DURATION         seconds (60)
//   KILL_PRIMARY_AT  second at which to crash the primary provider (never)

import http from 'k6/http';
import { Counter, Rate, Trend } from 'k6/metrics';

const GATEWAY = 'http://gateway:8000';
const RATE = Number(__ENV.RATE || 50);
const DURATION = Number(__ENV.DURATION || 60);
const KILL_AT = __ENV.KILL_PRIMARY_AT ? Number(__ENV.KILL_PRIMARY_AT) : null;

const latency = new Trend('latency_ms');
const overhead = new Trend('overhead_ms');
const success = new Rate('success');
const servedBy = {
  primary: new Counter('served_by_primary'),
  backup: new Counter('served_by_backup'),
};

const scenarios = {
  chat: {
    executor: 'constant-arrival-rate',
    exec: 'chat',
    rate: RATE,
    timeUnit: '1s',
    duration: `${DURATION}s`,
    preAllocatedVUs: RATE,
    maxVUs: RATE * 10,
  },
};
if (KILL_AT !== null) {
  scenarios.kill = {
    executor: 'shared-iterations',
    exec: 'killPrimary',
    startTime: `${KILL_AT}s`,
    vus: 1,
    iterations: 1,
  };
}

export const options = {
  scenarios,
  thresholds: { success: ['rate>0.99'] },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
};

export function setup() {
  const params = { headers: { 'X-Admin-Key': 'loadtest', 'Content-Type': 'application/json' } };
  const team = http.post(
    `${GATEWAY}/admin/teams`,
    JSON.stringify({
      name: `load-test-${Date.now()}`,
      monthly_budget_usd: 1000000,
      rpm_limit: 10000000,
      tpm_limit: 1000000000,
    }),
    params,
  );
  return { key: http.post(`${GATEWAY}/admin/teams/${team.json('id')}/keys`, null, params).json('key') };
}

export function chat({ key }) {
  const response = http.post(
    `${GATEWAY}/v1/chat/completions`,
    JSON.stringify({ model: 'smart', messages: [{ role: 'user', content: 'What is our refund policy?' }] }),
    { headers: { Authorization: `Bearer ${key}`, 'Content-Type': 'application/json' } },
  );
  success.add(response.status === 200);
  if (response.status !== 200) return;
  latency.add(response.timings.duration);
  overhead.add(response.timings.duration - Number(response.headers['X-Gateway-Provider-Ms']));
  servedBy[response.headers['X-Gateway-Provider']].add(1);
}

export function killPrimary() {
  // The crash cuts this request off too, so k6 warns about it. That is expected.
  http.post('http://primary:9000/crash', null, { timeout: '2s' });
}

export function handleSummary({ metrics }) {
  const row = (name, metric) => {
    const cells = ['med', 'p(95)', 'p(99)', 'max'].map((stat) => metric.values[stat].toFixed(1));
    return `| ${name} | ${cells.join(' | ')} |`;
  };
  const count = (metric) => (metric ? metric.values.count : 0);
  const sent = metrics.success.values.passes + metrics.success.values.fails;
  const lines = [
    '',
    `Requests: ${sent} (${(sent / DURATION).toFixed(1)} per second)`,
    `Success rate: ${(metrics.success.values.rate * 100).toFixed(3)}% (${metrics.success.values.fails} failed)`,
    `Served by primary: ${count(metrics.served_by_primary)}, by backup: ${count(metrics.served_by_backup)}`,
    `Not sent because the load generator fell behind: ${count(metrics.dropped_iterations)}`,
    '',
    '| Milliseconds | p50 | p95 | p99 | Max |',
    '|---|---|---|---|---|',
    row('Total latency', metrics.latency_ms),
    row('Gateway overhead', metrics.overhead_ms),
    '',
  ];
  return { stdout: `${lines.join('\n')}\n` };
}

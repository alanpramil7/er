import http from 'k6/http'
import { check, sleep } from 'k6'

export const options = {
  scenarios: {
    ci_search: {
      executor: 'constant-vus',
      vus: Number(__ENV.VUS || 4),
      duration: __ENV.DURATION || '20s',
    },
  },
  thresholds: {
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<250', 'p(99)<500'],
    'http_req_duration{query_class:identifier}': ['p(95)<150'],
    'http_req_duration{query_class:name}': ['p(95)<250'],
  },
}

const baseUrl = __ENV.BASE_URL || 'http://127.0.0.1:8000'
const headers = {
  Authorization: `Bearer ${__ENV.TOKEN}`,
  'Content-Type': 'application/json',
  'X-Purpose-Code': 'CUSTOMER_SERVICE',
}
const queries = [
  ['identifier', 'reg:00001001'],
  ['name', 'Global Trading Limited'],
  ['alias', 'Global Trading'],
  ['typo', 'Glboal Trading Limited'],
  ['filtered', 'name:global country:GB -status:dissolved'],
  ['zero', 'No Such Synthetic Company 999999'],
]

export default function () {
  const [queryClass, query] = queries[Math.floor(Math.random() * queries.length)]
  const response = http.post(
    `${baseUrl}/v1/companies:search`,
    JSON.stringify({ query, limit: 10 }),
    { headers, tags: { query_class: queryClass } },
  )
  check(response, {
    'search returns 200': (value) => value.status === 200,
    'search has results array': (value) => Array.isArray(value.json('results')),
  })

  if (queryClass === 'identifier' && response.status === 200) {
    const companyId = response.json('results.0.company_id')
    if (companyId) {
      check(
        http.get(`${baseUrl}/v1/companies/${companyId}`, {
          headers,
          tags: { query_class: 'profile' },
        }),
        { 'profile returns 200': (value) => value.status === 200 },
      )
      check(
        http.get(`${baseUrl}/v1/companies/${companyId}/relationships?depth=1&limit=10`, {
          headers,
          tags: { query_class: 'relationships' },
        }),
        { 'relationships return 200': (value) => value.status === 200 },
      )
    }
  }
  sleep(0.05)
}

export function handleSummary(data) {
  const metric = data.metrics.http_req_duration.values
  const requests = data.metrics.http_reqs.values
  const failures = data.metrics.http_req_failed.values
  const summary = {
    corpus: 'ci-150-source-records',
    environment: 'single-workstation-local-compose',
    requests: requests.count,
    requests_per_second: requests.rate,
    error_rate: failures.rate,
    latency_ms: {
      average: metric.avg,
      median: metric.med,
      p90: metric['p(90)'] ?? metric.med,
      p95: metric['p(95)'] ?? metric.max,
      p99: metric['p(99)'] ?? metric.max,
      max: metric.max,
    },
    limitations: [
      'Not evidence for 10M-500M records',
      'Not evidence for production HA, IAM, TLS, or the 50-100 ms production p95 SLO',
    ],
  }
  const markdown = `# Local latency benchmark\n\n- Requests: ${summary.requests}\n- Requests/sec: ${summary.requests_per_second.toFixed(2)}\n- Error rate: ${(summary.error_rate * 100).toFixed(3)}%\n- p50: ${summary.latency_ms.median.toFixed(2)} ms\n- p95: ${summary.latency_ms.p95.toFixed(2)} ms\n- p99: ${summary.latency_ms.p99.toFixed(2)} ms\n- Max: ${summary.latency_ms.max.toFixed(2)} ms\n\nThis is a local 150-record regression run, not a production capacity or SLO claim.\n`
  return {
    stdout: markdown,
    'artifacts/benchmark-ci.json': JSON.stringify(summary, null, 2),
    'artifacts/benchmark-ci.md': markdown,
  }
}

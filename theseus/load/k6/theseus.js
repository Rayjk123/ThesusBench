// TheseusBench k6 helper library. Mounted read-only at /lib/theseus.js by theseus.load.
//
// Every request is logged as one JSON line on stderr (k6 runs with --log-format raw):
//   {"t": <start ms>, "n": <op name>, "s": <status>, "d": <ms>, "ok": 0|1, "id"?: <message id>}
// plus two event lines: {"ev":"pool", ...} and {"ev":"start","t":...} (end of setup(), just
// before the scenario starts). The harness computes windows, p95 and error rates from these
// lines, never from k6's own summary.
//
// Safety (production holds persistence-ledger records): the traffic only ever reads, PATCHes
// or DELETEs message ids that this k6 run created itself. GET and PATCH use the pool that this
// run's setup() created (falling back to this VU's own creates); DELETE only removes messages
// this VU created. It never touches seeded or ledger ids. The harness verifies this from the
// raw log (foreign_ids, which must be 0). A request is an error unless its status is exactly
// the expected one: POST 201, GET 200, PATCH 200, DELETE 204, list 200.
import http from 'k6/http';

const BASE = __ENV.TARGET || 'http://lb:8080';
const RATE = parseInt(__ENV.RATE || '10', 10);
const TIME_UNIT = __ENV.TIME_UNIT || '1s';
const DURATION = __ENV.DURATION || '60s';
const POOL = parseInt(__ENV.POOL || '100', 10);
const MIX = JSON.parse(__ENV.MIX || '{"get": 1}');
const TIMEOUT = __ENV.REQ_TIMEOUT || '10s';
const MAX_VUS = parseInt(__ENV.MAX_VUS || '200', 10);

export function options() {
  return {
    scenarios: {
      load: {
        executor: 'constant-arrival-rate',
        rate: RATE,
        timeUnit: TIME_UNIT,
        duration: DURATION,
        preAllocatedVUs: Math.min(MAX_VUS, Math.max(10, Math.ceil(RATE / 4))),
        maxVUs: MAX_VUS,
        gracefulStop: '5s',
      },
    },
    setupTimeout: '300s',
    summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  };
}

function log(rec) {
  console.log(JSON.stringify(rec));
}

function text() {
  return 'load ' + Math.random().toString(36).slice(2) + ' ' + Date.now();
}

function idOf(res) {
  try {
    const id = res.json('id');
    return id === undefined || id === null ? null : id;
  } catch (e) {
    return null;
  }
}

function request(name, method, path, body, expect, extra) {
  const params = { tags: { name }, timeout: TIMEOUT, headers: {} };
  let payload = null;
  if (body !== null && body !== undefined) {
    payload = JSON.stringify(body);
    params.headers['Content-Type'] = 'application/json';
  }
  const t = Date.now();
  const res = http.request(method, BASE + path, payload, params);
  const rec = { t, n: name, s: res.status, d: Math.round(res.timings.duration * 100) / 100,
                ok: res.status === expect ? 1 : 0 };
  return { res, rec: Object.assign(rec, extra || {}) };
}

function msgPath(id) {
  return '/messages/' + encodeURIComponent(String(id));
}

// setup(): create the read pool, then mark the scenario start.
export function setup() {
  const pool = [];
  let left = POOL;
  let failures = 0;
  while (left > 0 && failures < 20) {
    const n = Math.min(left, 25);
    const reqs = [];
    for (let i = 0; i < n; i++) {
      reqs.push({ method: 'POST', url: BASE + '/messages', body: JSON.stringify({ body: text() }),
                  params: { headers: { 'Content-Type': 'application/json' }, tags: { name: 'pool' },
                            timeout: TIMEOUT } });
    }
    const t = Date.now();
    const resps = http.batch(reqs);
    for (const r of resps) {
      const id = r.status === 201 ? idOf(r) : null;
      log({ t, n: 'pool', s: r.status, d: Math.round(r.timings.duration * 100) / 100,
            ok: id !== null ? 1 : 0, id: id === null ? undefined : id });
      if (id !== null) pool.push(id); else failures++;
    }
    left -= n;
  }
  log({ ev: 'pool', size: pool.length, wanted: POOL });
  log({ ev: 'start', t: Date.now() });
  return { pool };
}

// Messages this VU created during the run (each VU has its own JS runtime).
const mine = [];

function pickFrom(arr) {
  return arr[Math.floor(Math.random() * arr.length)];
}

function readTarget(data) {
  if (data && data.pool && data.pool.length) return pickFrom(data.pool);
  if (mine.length) return pickFrom(mine);
  return null;
}

export const ops = {
  get(data) {
    const id = readTarget(data);
    if (id === null) return ops.post(data);
    log(request('get', 'GET', msgPath(id), null, 200, { id }).rec);
  },
  post() {
    const { res, rec } = request('post', 'POST', '/messages', { body: text() }, 201);
    const id = res.status === 201 ? idOf(res) : null;
    if (id !== null) { rec.id = id; mine.push(id); }
    log(rec);
  },
  patch(data) {
    const id = readTarget(data);
    if (id === null) return ops.post(data);
    log(request('patch', 'PATCH', msgPath(id), { body: text() }, 200, { id }).rec);
  },
  delete(data) {
    if (!mine.length) return ops.post(data);
    const id = mine.splice(Math.floor(Math.random() * mine.length), 1)[0];
    log(request('delete', 'DELETE', msgPath(id), null, 204, { id }).rec);
  },
  list(data, query) {
    log(request('list', 'GET', '/messages' + (query || ''), null, 200).rec);
  },
};

// Run one iteration: pick an op by the MIX weights (from load.yaml) and call it.
// `custom` may override or add ops, e.g. {list: (data) => ops.list(data, '?offset=10')}.
export function iterate(data, custom) {
  const table = Object.assign({}, ops, custom || {});
  let total = 0;
  for (const k in MIX) total += MIX[k];
  let r = Math.random() * total;
  for (const k in MIX) {
    r -= MIX[k];
    if (r < 0) return table[k](data);
  }
  const keys = Object.keys(MIX);
  return table[keys[keys.length - 1]](data);
}

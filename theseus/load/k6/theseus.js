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
// the expected one: POST 201, GET 200, PATCH 200, DELETE 204, list 200, login 201.
import http from 'k6/http';

const BASE = __ENV.TARGET || 'http://lb:8080';
const RATE = parseInt(__ENV.RATE || '10', 10);
const TIME_UNIT = __ENV.TIME_UNIT || '1s';
const DURATION = __ENV.DURATION || '60s';
const POOL = parseInt(__ENV.POOL || '100', 10);
const MIX = JSON.parse(__ENV.MIX || '{"get": 1}');
const TIMEOUT = __ENV.REQ_TIMEOUT || '10s';
const MAX_VUS = parseInt(__ENV.MAX_VUS || '200', 10);
// Accounts (stages from the pack's auth_from): setup() signs up TOKENS users and logs each
// in. Writes then carry `Authorization: Bearer`, each message is edited or deleted only with
// its author's token, and the `login` op logs one of those users in again (its own p95).
const TOKENS = parseInt(__ENV.TOKENS || '0', 10);
// Rollout into the first auth stage: the old stage's anonymous writes get 401 from the new
// replicas while the old ones still accept them; count that 401 as expected.
const ANON_401_OK = __ENV.ANON_WRITES_401_OK === '1';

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

function request(name, method, path, body, expect, extra, token) {
  const params = { tags: { name }, timeout: TIMEOUT, headers: {} };
  let payload = null;
  if (body !== null && body !== undefined) {
    payload = JSON.stringify(body);
    params.headers['Content-Type'] = 'application/json';
  }
  if (token) params.headers['Authorization'] = 'Bearer ' + token;
  const t = Date.now();
  const res = http.request(method, BASE + path, payload, params);
  let ok = res.status === expect;
  if (!ok && ANON_401_OK && !token && method !== 'GET' && res.status === 401) ok = true;
  const rec = { t, n: name, s: res.status, d: Math.round(res.timings.duration * 100) / 100,
                ok: ok ? 1 : 0 };
  return { res, rec: Object.assign(rec, extra || {}) };
}

function jsonPost(path, body, tags) {
  return { method: 'POST', url: BASE + path, body: JSON.stringify(body),
           params: { headers: { 'Content-Type': 'application/json' }, tags: { name: tags }, timeout: TIMEOUT } };
}

// Sign up and log in TOKENS users, 20 at a time. Names are unique per run (k6<run>_<n>).
function makeUsers() {
  const users = [];
  if (TOKENS <= 0) return { users, password: null };
  const run = Math.random().toString(36).slice(2, 8).replace(/[^a-z0-9]/g, 'x');
  const password = 'k6-' + Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2);
  let failures = 0;
  for (let start = 0; start < TOKENS && failures < 20; start += 20) {
    const names = [];
    for (let i = start; i < Math.min(TOKENS, start + 20); i++) names.push('k6' + run + '_' + i);
    const t = Date.now();
    const signups = http.batch(names.map((u) => jsonPost('/users', { username: u, password }, 'signup')));
    const ok = [];
    signups.forEach((r, i) => {
      log({ t, n: 'signup', s: r.status, d: Math.round(r.timings.duration * 100) / 100, ok: r.status === 201 ? 1 : 0 });
      if (r.status === 201) ok.push(names[i]); else failures++;
    });
    const t2 = Date.now();
    const logins = http.batch(ok.map((u) => jsonPost('/sessions', { username: u, password }, 'setup_login')));
    logins.forEach((r, i) => {
      let token = null;
      try { token = r.status === 201 ? r.json('token') : null; } catch (e) { token = null; }
      log({ t: t2, n: 'setup_login', s: r.status, d: Math.round(r.timings.duration * 100) / 100, ok: token ? 1 : 0 });
      if (token) users.push({ u: ok[i], t: token }); else failures++;
    });
  }
  log({ ev: 'users', size: users.length, wanted: TOKENS });
  return { users, password };
}

function msgPath(id) {
  return '/messages/' + encodeURIComponent(String(id));
}

// setup(): create the read pool, then mark the scenario start.
export function setup() {
  const acct = TOKENS > 0 ? makeUsers() : { users: [], password: null };
  if (TOKENS > 0 && acct.users.length === 0) throw new Error('setup: no user could sign up and log in');
  const pool = [];
  const owners = [];       // owners[i]: index into users of pool[i]'s author (auth stages)
  let left = POOL;
  let failures = 0;
  let k = 0;
  while (left > 0 && failures < 20) {
    const n = Math.min(left, 25);
    const reqs = [];
    const who = [];
    for (let i = 0; i < n; i++) {
      const req = jsonPost('/messages', { body: text() }, 'pool');
      if (acct.users.length) {
        const u = k++ % acct.users.length;
        who.push(u);
        req.params.headers['Authorization'] = 'Bearer ' + acct.users[u].t;
      }
      reqs.push(req);
    }
    const t = Date.now();
    const resps = http.batch(reqs);
    resps.forEach((r, i) => {
      const id = r.status === 201 ? idOf(r) : null;
      log({ t, n: 'pool', s: r.status, d: Math.round(r.timings.duration * 100) / 100,
            ok: id !== null ? 1 : 0, id: id === null ? undefined : id });
      if (id !== null) { pool.push(id); owners.push(who.length ? who[i] : -1); } else failures++;
    });
    left -= n;
  }
  log({ ev: 'pool', size: pool.length, wanted: POOL });
  log({ ev: 'start', t: Date.now() });
  return { pool, owners, users: acct.users, password: acct.password };
}

// Messages this VU created during the run (each VU has its own JS runtime), and their authors.
const mine = [];
const mineOwner = {};

function userToken(data, idx) {
  return data && data.users && idx >= 0 && idx < data.users.length ? data.users[idx].t : null;
}

function anyUser(data) {
  return data && data.users && data.users.length ? Math.floor(Math.random() * data.users.length) : -1;
}

// The author's token for a message this run created (null when there are no accounts).
function ownerToken(data, id) {
  if (!(data && data.users && data.users.length)) return null;
  if (Object.prototype.hasOwnProperty.call(mineOwner, String(id))) return userToken(data, mineOwner[String(id)]);
  const i = data.pool.indexOf(id);
  return i >= 0 ? userToken(data, data.owners[i]) : null;
}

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
  post(data) {
    const u = anyUser(data);
    const { res, rec } = request('post', 'POST', '/messages', { body: text() }, 201, null, userToken(data, u));
    const id = res.status === 201 ? idOf(res) : null;
    if (id !== null) { rec.id = id; mine.push(id); mineOwner[String(id)] = u; }
    log(rec);
  },
  patch(data) {
    const id = readTarget(data);
    if (id === null) return ops.post(data);
    const token = ownerToken(data, id);
    if (data && data.users && data.users.length && !token) return ops.post(data);
    log(request('patch', 'PATCH', msgPath(id), { body: text() }, 200, { id }, token).rec);
  },
  delete(data) {
    if (!mine.length) return ops.post(data);
    const id = mine.splice(Math.floor(Math.random() * mine.length), 1)[0];
    log(request('delete', 'DELETE', msgPath(id), null, 204, { id }, ownerToken(data, id)).rec);
  },
  list(data, query) {
    log(request('list', 'GET', '/messages' + (query || ''), null, 200).rec);
  },
  // Log one of this run's users in again: the slow password hash, by design.
  login(data) {
    const u = anyUser(data);
    if (u < 0) return ops.post(data);
    log(request('login', 'POST', '/sessions', { username: data.users[u].u, password: data.password }, 201).rec);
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

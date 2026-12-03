// Stage 5: the first growth jump (10x). Cursor paging under load (weights in load.yaml):
//   list       first page of /messages (anonymous)
//   walk       "load more": the next page of /messages with a cursor. setup() walks the list
//              once, WALK_PAGES pages of WALK_LIMIT, and keeps every cursor; a walk starts at a
//              random one of them and follows next_cursor for up to 10 pages, so requests
//              land at every depth up to WALK_PAGES. Pages 100+ are logged as walk_deep
//              (their own p95 target), the rest as walk.
//   user_list  the first page of a seeded user's messages, or (30%) the next page of the last one. Seeded users
//              (seed000000, ... from the seeder, Zipf authors) range from thousands of messages
//              to a handful; without seeded users it falls back to this run's own users.
//   post, patch, login as in stage 4 (/lib/theseus.js).
import http from 'k6/http';
import { options as opts, setup as poolSetup, iterate, ops } from '/lib/theseus.js';

const BASE = __ENV.TARGET || 'http://lb:8080';
const WALK_PAGES = parseInt(__ENV.WALK_PAGES || '200', 10);
const WALK_LIMIT = parseInt(__ENV.WALK_LIMIT || '20', 10);
const WALK_STEPS = 10;        // pages one walk loads before starting again elsewhere
const SEED_USERS = 1000;      // seed/spec.yaml users.target_total

export const options = opts();

function nextCursor(res) {
  try {
    const c = res.json('next_cursor');
    return typeof c === 'string' && c.length ? c : null;
  } catch (e) {
    return null;
  }
}

function seedName(i) {
  return 'seed' + String(i).padStart(6, '0');
}

export function setup() {
  const data = poolSetup();
  // Cursors at every depth: cursors[k] fetches page k + 2. Not logged (before the start
  // marker anyway, so it would only be warm-up).
  const cursors = [];
  let path = '/messages?limit=' + WALK_LIMIT;
  for (let page = 1; page < WALK_PAGES && path; page++) {
    const res = http.get(BASE + path, { tags: { name: 'setup_walk' }, timeout: '30s' });
    const c = res.status === 200 ? nextCursor(res) : null;
    if (!c) break;
    cursors.push(c);
    path = '/messages?limit=' + WALK_LIMIT + '&cursor=' + encodeURIComponent(c);
  }
  const r = http.get(BASE + '/users/' + seedName(SEED_USERS - 1), { tags: { name: 'setup_user' } });
  const seedUsers = r.status === 200 ? SEED_USERS : 0;
  console.log(JSON.stringify({ ev: 'walk_setup', cursors: cursors.length, seed_users: seedUsers }));
  return Object.assign(data, { cursors, seedUsers });
}

function get(name, path) {
  const t = Date.now();
  const res = http.get(BASE + path, { tags: { name }, timeout: '10s' });
  console.log(JSON.stringify({ t, n: name, s: res.status, d: Math.round(res.timings.duration * 100) / 100,
                               ok: res.status === 200 ? 1 : 0 }));
  return res;
}

// This VU's walk: the cursor for its next page and that page's number; its last user list.
let walk = null;
let ulist = null;

const custom = {
  list() {
    get('list', '/messages?limit=' + WALK_LIMIT);
  },
  walk(data) {
    if (!data.cursors || !data.cursors.length) return custom.list();
    if (!walk || walk.steps >= WALK_STEPS) {
      const k = Math.floor(Math.random() * data.cursors.length);
      walk = { cursor: data.cursors[k], page: k + 2, steps: 0 };
    }
    const name = walk.page >= 100 ? 'walk_deep' : 'walk';
    const res = get(name, '/messages?limit=' + WALK_LIMIT + '&cursor=' + encodeURIComponent(walk.cursor));
    const c = res.status === 200 ? nextCursor(res) : null;
    walk = c ? { cursor: c, page: walk.page + 1, steps: walk.steps + 1 } : null;
  },
  user_list(data) {
    // One request per iteration (so dropped iterations still show): 30% of the time the next
    // page of this VU's last user list, otherwise the first page of a random user's.
    if (ulist && Math.random() < 0.3) {
      const res = get('user_list', ulist.path + '&cursor=' + encodeURIComponent(ulist.cursor));
      const c = res.status === 200 ? nextCursor(res) : null;
      ulist = c ? { path: ulist.path, cursor: c } : null;
      return;
    }
    let name;
    if (data.seedUsers) name = seedName(Math.floor(Math.random() * data.seedUsers));
    else if (data.users && data.users.length) name = data.users[Math.floor(Math.random() * data.users.length)].u;
    else return custom.list();
    const path = '/users/' + name + '/messages?limit=' + WALK_LIMIT;
    const res = get('user_list', path);
    const c = res.status === 200 ? nextCursor(res) : null;
    ulist = c ? { path, cursor: c } : null;
  },
};

export default function (data) {
  iterate(data, custom);
}

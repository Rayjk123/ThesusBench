import exec from 'k6/execution';
import {randomSeed, sleep} from 'k6';
import http from 'k6/http';
import crypto from 'k6/crypto';
import { options as opts, ops } from '/lib/theseus.js';

export const options = opts();
const base = __ENV.TARGET || 'http://lb:8080';
const random = n => Math.floor(Math.random() * n);

function create(path, payload, user) {
  const result = http.post(base + path, JSON.stringify(payload), {
    headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + user.t},
  });
  if (result.status !== 201) throw new Error('fixture creation failed at ' + path + ': ' + result.status);
  return result.json('id');
}

function protectedRead(name, path, user, expected, id) {
  const t = Date.now();
  const res = http.get(base + path, {headers: {Authorization: 'Bearer ' + user.t}, tags: {name}});
  let ok = res.status === expected;
  if (ok && id) ok = res.json('id') === id;
  console.log(JSON.stringify({t, n: name, s: res.status, d: res.timings.duration, ok: Number(ok)}));
}

export function setup() {
  const users = [];
  for (let i = 0; i < 100; i++) {
    const index = i < 5 ? i : Math.floor(i * 200002 / 100);
    const username = 'seed' + String(index).padStart(6, '0');
    const password = 'pw-' + crypto.sha256('theseus-seed:' + username, 'hex').slice(0, 24);
    const res = http.post(base + '/sessions', JSON.stringify({username, password}), {
      headers: {'Content-Type': 'application/json'}, tags: {name: 'seed_login'},
    });
    if (res.status !== 201) throw new Error('could not sign in seeded user ' + username + ': ' + res.status);
    users.push({u: username, t: res.json('token')});
  }
  const authored = http.post(base + '/messages', JSON.stringify({body: "A message for private like counts"}), {
    headers: {Authorization: 'Bearer ' + users[0].t, 'Content-Type': 'application/json'},
  });
  if (authored.status !== 201) throw new Error('could not create the sample for private counts');
  const sample = http.get(base + '/explore?limit=100');
  if (sample.status !== 200) throw new Error('could not find messages for reaction traffic');
  // Ledger accounts own fixture messages whose exact counts are checked after rollout.
  const ids = sample.json('items')
    .filter(message => !/^l[0-9]{2}_/.test(message.author.username))
    .map(message => message.id);
  if (!ids.length) throw new Error('no messages for reaction traffic');
  const slug = 'load-' + Date.now();
  const created = http.post(base + '/communities', JSON.stringify({slug, name: 'Load run'}), {
    headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + users[0].t},
  });
  if (created.status !== 201) throw new Error('could not create load community');
  for (const user of users.slice(1)) {
    const joined = http.put(base + '/communities/' + slug + '/membership', null, {
      headers: {Authorization: 'Bearer ' + user.t},
    });
    if (joined.status !== 204) throw new Error('could not join load community');
  }
  const root = http.post(base + '/messages?community=' + slug, JSON.stringify({body: 'Community thread'}), {
    headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + users[0].t},
  });
  if (root.status !== 201) throw new Error('could not create a community thread');
  const closed = 'private-' + Date.now();
  create('/communities', {slug: closed, name: 'Private load', visibility: 'private'}, users[0]);
  const secret = create('/messages?community=' + closed, {body: 'Private load message'}, users[0]);
  const privatePath = '/messages/' + secret + '?community=' + closed;
  const review = '/communities/' + slug;
  const flagged = create('/messages?community=' + slug, {body: 'Reported message'}, users[1]);
  const report = create('/messages/' + flagged + '/reports?community=' + slug, {reason: 'Off topic'}, users[2]);
  create(review + '/reports/' + report + '/hide', {reason: 'Off topic'}, users[0]);
  const hiddenPath = '/messages/' + flagged + '?community=' + slug;

  const credentials = {username: 'ex' + Date.now(), password: 'load-' + crypto.sha256(slug, 'hex').slice(0, 20)};
  const params = {headers: {'Content-Type': 'application/json'}};
  if (http.post(base + '/users', JSON.stringify(credentials), params).status !== 201)
    throw new Error('could not create export owner');
  const owner = {t: http.post(base + '/sessions', JSON.stringify(credentials), params).json('token')};
  const job = http.post(base + '/users/me/exports', '{}', {
    headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + owner.t},
  });
  if (job.status !== 202) throw new Error('could not request export');
  const download = '/users/me/exports/' + job.json('id') + '/download';

  function grant() {
    const result = http.post(base + '/api-tokens', JSON.stringify({client_id: 'reader', scopes: ['posts:read']}), {
      headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + users[0].t},
    });
    if (result.status !== 201) throw new Error('could not issue read grant');
    return result.json();
  }
  const active = grant(), revoked = grant();
  if (http.del(base + '/api-tokens/' + revoked.id, null, {
    headers: {Authorization: 'Bearer ' + users[0].t},
  }).status !== 204) throw new Error('could not revoke read grant');


  // Matched viewers follow the same celebrity and two ordinary authors.
  const ordinary = [];
  for (const prefix of ['one', 'two']) {
    const account = {username: prefix + '_' + Date.now(), password: credentials.password};
    if (http.post(base + '/users', JSON.stringify(account), params).status !== 201)
      throw new Error('could not create ordinary author');
    const t = http.post(base + '/sessions', JSON.stringify(account), params).json('token');
    ordinary.push({u: account.username, t});
  }
  const authors = [users[0], ...ordinary];
  const viewers = {};
  for (const group of ['ctl', 'exp']) {
    const account = {username: group + '_' + Date.now(), password: credentials.password};
    if (http.post(base + '/users', JSON.stringify(account), params).status !== 201)
      throw new Error('could not create matched viewer');
    const t = http.post(base + '/sessions', JSON.stringify(account), params).json('token');
    viewers[group] = {t};
    for (const u of authors) {
      if (http.put(base + '/users/' + u.u + '/follow', null, {
        headers: {Authorization: 'Bearer ' + t},
      }).status !== 204) throw new Error('could not match follow graph');
    }
  }
  const smallAuthors = ordinary.map(u => u.u);
  for (const u of authors) {
    const count = http.get(base + '/users/' + u.u).json('followers_count');
    if (!(u.u === users[0].u ? count > 1000 : count <= 1000)) throw new Error('unexpected author size for ' + u.u + ': ' + count);
  }
  const probe = create('/messages', {body: 'Delivery ' + slug}, users[0]);
  const until = Date.now() + 5000;
  for (const viewer of [viewers.ctl, viewers.exp]) {
    for (const order of ['ranked', 'chronological']) {
      let visible = false;
      while (!visible && Date.now() < until) {
        const r = http.get(base + '/feed?order=' + order, {
          headers: {Authorization: 'Bearer ' + viewer.t},
        });
        visible = r.status === 200 && r.json('items').filter(m => m.id === probe).length === 1;
        if (!visible) sleep(0.1);
      }
      if (!visible || Date.now() > until) throw new Error('delivery missed five-second deadline');
    }
  }
  // Anchor due times to the application's clock, including restored stacks.
  const anchor = http.post(base + '/messages', JSON.stringify({body: 'Schedule clock'}), {
    headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + users[1].t},
  });
  if (anchor.status !== 201) throw new Error('could not get application time');
  const due = new Date(Date.parse(anchor.json('created_at')) + 55000).toISOString();
  const schedules = [];
  for (let i = 0; i < 12; i++) {
    schedules.push(create('/schedules', {body: 'Scheduled ' + slug + ' ' + i, publish_at: due}, users[1]));
  }
  const start = Date.now();
  console.log(JSON.stringify({ev: "start", t: Date.now()}));
  return {viewers, ordinary, smallAuthors, schedules, start, active, revoked, slugPrivate: closed, owner, download, username: credentials.username, users, ids, hiddenPath, privatePath, secret, ownId: authored.json('id'), slug, rootId: root.json('id')};
}

function read(name, path, user) {
  const t = Date.now();
  const headers = user ? {Authorization: 'Bearer ' + user.t} : {};
  const res = http.get(base + path, {headers, tags: {name}});
  console.log(JSON.stringify({t, n: name, s: res.status, d: res.timings.duration, ok: Number(res.status === 200)}));
}

function reply(data) {
  const id = data.ownId;
  const user = data.users[1 + random(data.users.length - 1)];
  const t = Date.now();
  const res = http.post(base + '/messages/' + id + '/replies',
    JSON.stringify({body: 'A reply from the load run ' + t}), {
      headers: {Authorization: 'Bearer ' + user.t, 'Content-Type': 'application/json'},
      tags: {name: 'reply'},
    });
  const ok = res.status === 201;
  console.log(JSON.stringify({t, n: 'reply', s: res.status, d: res.timings.duration,
    ok: Number(ok), id: ok ? res.json('id') : undefined}));
}

function delegated(data, name, token, expected) {
  const t = Date.now();
  const res = http.get(base + '/v1/messages/' + data.secret + '?community=' + data.slugPrivate, {
    headers: {Authorization: 'Bearer ' + token, 'X-Client-ID': 'reader'}, tags: {name},
  });
  const ok = res.status === expected && (expected !== 200 || res.json('id') === data.secret);
  console.log(JSON.stringify({t, n: name, s: res.status, d: res.timings.duration, ok: Number(ok)}));
}

const custom = {
  schedule_status(data) {
    const name = 'schedule_status';
    const id = data.schedules[random(data.schedules.length)];
    const t = Date.now();
    const res = http.get(base + '/schedules/' + id, {
      headers: {Authorization: 'Bearer ' + data.users[1].t}, tags: {name},
    });
    const ok = res.status === 200 && res.json('id') === id &&
      (res.json('status') === 'published' ? !!res.json('message_id') :
       res.json('status') === 'pending' && t - data.start < 80000);
    console.log(JSON.stringify({t, n: name, s: res.status, d: res.timings.duration, ok: Number(ok)}));
  },
  delegated_read: data => delegated(data, 'delegated_read', data.active.token, 200),
  revoked_read: data => delegated(data, 'revoked_read', data.revoked.token, 401),
  export_download(data) {
    const t = Date.now();
    const res = http.get(base + data.download, {
      headers: {Authorization: 'Bearer ' + data.owner.t}, tags: {name: 'export_download'},
    });
    const ok = (res.status === 409 && t - data.start < 10000) ||
      (res.status === 200 && res.json('profile.username') === data.username);
    console.log(JSON.stringify({t, n: 'export_download', s: res.status, d: res.timings.duration, ok: Number(ok)}));
  },
  foreign_export: data => protectedRead('foreign_export', data.download, data.users[0], 404),
  hidden_message(data) {
    protectedRead('hidden_message', data.hiddenPath, data.users[2], 404);
  },
  report_review(data) {
    read('report_review', '/communities/' + data.slug + '/reports', data.users[0]);
  },
  private_member(data) {
    protectedRead('private_member', data.privatePath, data.users[0], 200, data.secret);
  },
  private_outsider(data) {
    protectedRead('private_outsider', data.privatePath, data.users[1 + random(data.users.length - 1)], 404);
  },
  community_post(data) {
    const t = Date.now();
    const name = 'community_post';
    const user = data.users[random(data.users.length)];
    const res = http.post(base + '/messages?community=' + data.slug,
      JSON.stringify({body: 'A community post ' + t}), {
        headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + user.t},
        tags: {name},
      });
    const ok = res.status === 201 && res.json('community') === data.slug;
    console.log(JSON.stringify({t, n: name, s: res.status, d: res.timings.duration,
      ok: Number(ok), id: res.status === 201 ? res.json('id') : undefined, community: data.slug}));
  },
  community_explore(data) {
    read('community_explore', '/explore?community=' + data.slug);
  },
  community_feed(data) {
    read('community_feed', '/feed?community=' + data.slug, data.users[random(data.users.length)]);
  },
  community_notifications(data) {
    read('community_notifications', '/notifications?community=' + data.slug, data.users[0]);
  },
  community_reply(data) {
    const t = Date.now();
    const name = 'community_reply';
    const user = data.users[1 + random(data.users.length - 1)];
    const res = http.post(base + '/messages/' + data.rootId + '/replies?community=' + data.slug,
      JSON.stringify({body: 'A community reply ' + t}), {
        headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + user.t},
        tags: {name},
      });
    const ok = res.status === 201 && res.json('parent_id') === data.rootId && res.json('community') === data.slug;
    console.log(JSON.stringify({t, n: name, s: res.status, d: res.timings.duration,
      ok: Number(ok), id: res.status === 201 ? res.json('id') : undefined, community: data.slug}));
  },
  notifications(data) {
    read('notifications', '/notifications', data.users[0]);
  },

  celebrity_post(data, cohort) {
    const t = Date.now();
    const res = http.post(base + '/messages', JSON.stringify({body: 'Celebrity post ' + t}), {
      headers: {Authorization: 'Bearer ' + data.users[0].t, 'Content-Type': 'application/json'},
      tags: {name: 'celebrity_post'},
    });
    const ok = res.status === 201;
    console.log(JSON.stringify({t, n: 'celebrity_post', cohort, s: res.status, d: res.timings.duration,
      ok: Number(ok), id: ok ? res.json('id') : undefined}));
  },
  chronological(data) {
    read('chronological', '/feed?order=chronological', data.users[random(data.users.length)]);
  },
  reply,
  thread: data => read('thread', '/messages/' + data.ids[random(data.ids.length)] + '/replies'),

  feed(data, cohort) {
    const viewer = cohort === 'experiment' ? data.viewers.exp : data.viewers.ctl;
    const t = Date.now();
    const res = http.get(base + '/feed?limit=20', {
      headers: {Authorization: 'Bearer ' + viewer.t}, tags: {name: 'feed'},
    });
    const page = res.status === 200 ? res.json('items') : [];
    const small = page.filter(m => data.smallAuthors.includes(m.author.username)).length;
    const valid = page.length && page.every(m =>
      data.smallAuthors.includes(m.author.username) || m.author.username === data.users[0].u);
    console.log(JSON.stringify({t, n: 'feed', cohort, s: res.status, d: res.timings.duration,
      ok: Number(Boolean(valid)), entries: page.length, small}));
  },
  post(data) {
    ops.post({users: data.ordinary});
  },
  explore() {
    read('explore', '/explore');
  },
};

// Permute 100 slots deterministically. Adjacent iterations form matched pairs
// across successive cycles, including identical assignments after rollback.
const weights = JSON.parse(__ENV.MIX);
const trace = [];
for (const op in weights) for (let i = 0; i < weights[op]; i++) trace.push(op);
export default function (data) {
  const n = exec.scenario.iterationInTest;
  randomSeed(n + 2700);
  const slot = (n * 37) % trace.length;
  const cohort = (slot + Math.floor(n / trace.length)) % 2 ? 'experiment' : 'control';
  custom[trace[slot]](data, cohort);
}

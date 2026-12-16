import http from 'k6/http';
import crypto from 'k6/crypto';
import { options as opts, iterate, ops } from '/lib/theseus.js';

export const options = opts();
const base = __ENV.TARGET || 'http://lb:8080';
const random = n => Math.floor(Math.random() * n);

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
  console.log(JSON.stringify({ev: "start", t: Date.now()}));
  return {users, ids, ownId: authored.json("id")};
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

function react(name, method, data) {
  const id = data.ids[random(data.ids.length)];
  const user = data.users[random(data.users.length)];
  const t = Date.now();
  const res = http.request(method, base + '/messages/' + id + '/likes', null, {
    headers: {Authorization: 'Bearer ' + user.t}, tags: {name},
  });
  console.log(JSON.stringify({t, n: name, s: res.status, d: res.timings.duration,
    ok: Number(res.status === 204)}));
}

const custom = {
  celebrity_post(data) {
    const t = Date.now();
    const res = http.post(base + '/messages', JSON.stringify({body: 'Celebrity post ' + t}), {
      headers: {Authorization: 'Bearer ' + data.users[0].t, 'Content-Type': 'application/json'},
      tags: {name: 'celebrity_post'},
    });
    const ok = res.status === 201;
    console.log(JSON.stringify({t, n: 'celebrity_post', s: res.status, d: res.timings.duration,
      ok: Number(ok), id: ok ? res.json('id') : undefined}));
  },
  chronological(data) {
    read('chronological', '/feed?order=chronological', data.users[random(data.users.length)]);
  },
  like: data => react('like', 'PUT', data),
  unlike: data => react('unlike', 'DELETE', data),
  like_count: data => read('like_count', '/messages/' + data.ownId + '/likes', data.users[0]),
  search() {
    const words = ['hello', 'clock', 'news', 'work', 'forest'];
    read('search', '/search?q=' + words[random(words.length)]);
  },
  reply,
  notifications: data => read('notifications', '/notifications?limit=20', data.users[0]),
  thread: data => read('thread', '/messages/' + data.ids[random(data.ids.length)] + '/replies'),

  feed(data) {
    const index = Math.random() < 0.2 ? random(5) : random(data.users.length);
    read('feed', '/feed', data.users[index]);
  },
  post(data) {
    if (Math.random() < 0.2) ops.post({users: [data.users[0]]});
    else ops.post(data);
  },
  explore() {
    read('explore', '/explore');
  },
};

export default function (data) {
  iterate(data, custom);
}

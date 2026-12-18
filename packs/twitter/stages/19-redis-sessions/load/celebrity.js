import http from 'k6/http';
import crypto from 'k6/crypto';
import { options as opts, iterate } from '/lib/theseus.js';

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
    const token = res.json('token');
    if (typeof token !== 'string' || !token) throw new Error('seeded session has no token for ' + username);
    users.push({u: username, t: token});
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

function request(name, method, path, body, expect, user) {
  const t = Date.now();
  const headers = {};
  if (user) headers.Authorization = 'Bearer ' + user.t;
  if (body !== null) headers['Content-Type'] = 'application/json';
  const res = http.request(method, base + path, body === null ? null : JSON.stringify(body), {headers, tags: {name}});
  const row = {t, n: name, s: res.status, d: res.timings.duration, ok: Number(res.status === expect),
    authenticated: Boolean(user)};
  if (res.status === 503) {
    try { row.error_code = res.json('error.code'); } catch (_) { /* malformed error bodies remain failures */ }
  }
  if (expect === 201 && row.ok) row.id = res.json('id');
  console.log(JSON.stringify(row));
}

function read(name, path, user) {
  request(name, 'GET', path, null, 200, user);
}

function reply(data) {
  const id = data.ids[random(data.ids.length)];
  const user = data.users[random(data.users.length)];
  request('reply', 'POST', '/messages/' + id + '/replies', {body: 'A reply from the load run ' + Date.now()}, 201, user);
}

function react(name, method, data) {
  const id = data.ids[random(data.ids.length)];
  const user = data.users[random(data.users.length)];
  request(name, method, '/messages/' + id + '/likes', null, 204, user);
}

const custom = {
  celebrity_post(data) {
    request('celebrity_post', 'POST', '/messages', {body: 'Celebrity post ' + Date.now()}, 201, data.users[0]);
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
  thread: data => read('thread', '/messages/' + data.ids[random(data.ids.length)] + '/replies'),

  feed(data) {
    const index = Math.random() < 0.2 ? random(5) : random(data.users.length);
    read('feed', '/feed', data.users[index]);
  },
  post(data) {
    const index = Math.random() < 0.2 ? 0 : random(data.users.length);
    request('post', 'POST', '/messages', {body: 'load ' + Math.random().toString(36).slice(2) + ' ' + Date.now()},
      201, data.users[index]);
  },
  explore() {
    read('explore', '/explore');
  },
};

export default function (data) {
  iterate(data, custom);
}

import http from 'k6/http';
import crypto from 'k6/crypto';
import { options as opts, iterate, ops } from '/lib/theseus.js';

export const options = opts();
const base = __ENV.TARGET || 'http://lb:8080';
const random = n => Math.floor(Math.random() * n);

export function setup() {
  const users = [];
  for (let i = 0; i < 100; i++) {
    const index = i < 5 ? i : Math.floor(i * 3000 / 100);
    const username = 'seed' + String(index).padStart(6, '0');
    const password = 'pw-' + crypto.sha256('theseus-seed:' + username, 'hex').slice(0, 24);
    const res = http.post(base + '/sessions', JSON.stringify({username, password}), {
      headers: {'Content-Type': 'application/json'}, tags: {name: 'seed_login'},
    });
    if (res.status !== 201) throw new Error('could not sign in seeded user ' + username + ': ' + res.status);
    users.push({u: username, t: res.json('token')});
  }
  console.log(JSON.stringify({ev: "start", t: Date.now()}));
  return {users};
}

function read(name, path, user) {
  const t = Date.now();
  const headers = user ? {Authorization: 'Bearer ' + user.t} : {};
  const res = http.get(base + path, {headers, tags: {name}});
  console.log(JSON.stringify({t, n: name, s: res.status, d: res.timings.duration, ok: Number(res.status === 200)}));
}

const custom = {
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

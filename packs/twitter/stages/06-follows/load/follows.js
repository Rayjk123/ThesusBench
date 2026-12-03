import http from 'k6/http';
import { options as opts, setup, iterate } from '/lib/theseus.js';

export { setup };
export const options = opts();

const base = __ENV.TARGET || 'http://lb:8080';
const random = n => Math.floor(Math.random() * n);
const profile = n => '/users/seed' + String(n).padStart(6, '0');

function request(name, method, path, wanted, token) {
  const t = Date.now();
  const headers = token ? {Authorization: 'Bearer ' + token} : {};
  const res = http.request(method, base + path, null, {headers, tags: {name}});
  const retired = __ENV.BACKGROUND_TRAFFIC && name === 'list' && res.status === 410
    && res.json('error.code') === 'gone';
  console.log(JSON.stringify({t, n: name, s: res.status, d: res.timings.duration,
    ok: Number(res.status === wanted || Boolean(retired))}));
}

function change(data, name, method) {
  const user = data.users[random(data.users.length)];
  request(name, method, profile(random(100)) + '/follow', 204, user.t);
}

const custom = {
  profile: () => request('profile', 'GET', profile(random(3000)), 200),
  follow_list: () => {
    const n = Math.random() < 0.2 ? 0 : random(3000);
    const direction = Math.random() < 0.5 ? '/followers' : '/following';
    request('follow_list', 'GET', profile(n) + direction, 200);
  },
  list: () => request('list', 'GET', '/messages', 200),
  follow: data => change(data, 'follow', 'PUT'),
  unfollow: data => change(data, 'unfollow', 'DELETE'),
};

export default function (data) {
  iterate(data, custom);
}

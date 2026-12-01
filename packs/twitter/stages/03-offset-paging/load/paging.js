// Stage 3: like stage 2, with each list request at a uniform random offset in 0-10,000.
import { options as opts, setup as poolSetup, iterate, ops } from '/lib/theseus.js';

export const options = opts();
export const setup = poolSetup;

const custom = {
  list(data) {
    const offset = Math.floor(Math.random() * 10001);
    ops.list(data, '?limit=50&offset=' + offset);
  },
};

export default function (data) {
  iterate(data, custom);
}

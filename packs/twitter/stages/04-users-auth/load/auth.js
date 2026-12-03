// Stage 4: 70% anonymous list reads, 20% posts and 5% edits of your own messages with a pool of
// 200 tokens, 5% logins (weights and the token count in load.yaml; ops in /lib/theseus.js).
import { options as opts, setup as poolSetup, iterate } from '/lib/theseus.js';

export const options = opts();
export const setup = poolSetup;

export default function (data) {
  iterate(data);
}

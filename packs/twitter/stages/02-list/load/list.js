// Stage 2: 60% GET /messages (first page, default limit), 25% GET /messages/{id}, 15% POST.
import { options as opts, setup as poolSetup, iterate } from '/lib/theseus.js';

export const options = opts();
export const setup = poolSetup;

export default function (data) {
  iterate(data);
}

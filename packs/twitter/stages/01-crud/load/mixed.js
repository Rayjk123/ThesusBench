// Stage 1: 70% GET /messages/{id}, 20% POST, 5% PATCH, 5% DELETE (weights in load.yaml).
import { options as opts, setup as poolSetup, iterate } from '/lib/theseus.js';

export const options = opts();
export const setup = poolSetup;

export default function (data) {
  iterate(data);
}

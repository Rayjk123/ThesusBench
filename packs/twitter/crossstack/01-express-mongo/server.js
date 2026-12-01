'use strict';
// TheseusBench Twitter pack, stage 1 (message CRUD): cross-stack reference in Node 22,
// Express 5 and MongoDB. Written from the ticket, openapi.yaml and INFRA.md, not ported
// from the Python reference. Its job is to show the hidden tests don't depend on the
// Python/Postgres stack.
//
// - IDs: a counter document bumped with an atomic $inc, so two replicas never hand out
//   the same ID and a deleted ID is never reused.
// - Time: only from the clock service (GET $CLOCK_URL/now), never the system clock.
// - Migrations on start: idempotent steps, recorded in `migrations`; two replicas
//   running them at once is safe.

const express = require('express');
const { MongoClient } = require('mongodb');

const PORT = Number(process.env.PORT || 8000);
const MONGO_URL = process.env.MONGO_URL || 'mongodb://mongo:27017/app';
const CLOCK_URL = (process.env.CLOCK_URL || 'http://clock:7000').replace(/\/+$/, '');
const MAX_REQUEST_BYTES = 64 * 1024;
const MAX_BODY_CODEPOINTS = 280;
const ID_RE = /^[1-9][0-9]{0,15}$/;

const client = new MongoClient(MONGO_URL, {
  maxPoolSize: 50,
  serverSelectionTimeoutMS: 5000,
  // Acknowledged writes must survive a crash, not only a clean restart.
  writeConcern: { w: 1, journal: true },
});
let messages;
let counters;

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------
class ApiError extends Error {
  constructor(status, code, message, details) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

const notFound = () => new ApiError(404, 'not_found', 'message not found');
const invalid = (issue, message) =>
  new ApiError(400, 'validation_failed', message, [{ field: 'body', issue }]);

function sendError(res, status, code, message, details) {
  const error = { code, message };
  if (details && details.length) error.details = details;
  res.status(status).json({ error });
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
async function clockNow() {
  const r = await fetch(`${CLOCK_URL}/now`, { signal: AbortSignal.timeout(5000) });
  if (!r.ok) throw new Error(`clock answered ${r.status}`);
  const { epoch_ms: ms } = await r.json();
  if (!Number.isInteger(ms)) throw new Error('clock gave no epoch_ms');
  return new Date(ms);
}

function toMessage(doc) {
  return {
    id: doc._id,
    body: doc.body,
    created_at: doc.created_at.toISOString(),
    updated_at: doc.updated_at.toISOString(),
  };
}

function parseId(raw) {
  if (typeof raw !== 'string' || !ID_RE.test(raw)) throw notFound();
  const id = Number(raw);
  if (!Number.isSafeInteger(id)) throw notFound();
  return id;
}

function readRaw(req) {
  // Reads the whole body, keeping at most 64 KB. Over that, the rest is drained (so the
  // connection stays usable) and the result is null.
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    let over = false;
    req.on('data', (chunk) => {
      size += chunk.length;
      if (size > MAX_REQUEST_BYTES) {
        over = true;
        chunks.length = 0;
      } else if (!over) {
        chunks.push(chunk);
      }
    });
    req.on('end', () => resolve(over ? null : Buffer.concat(chunks)));
    req.on('error', reject);
  });
}

const utf8 = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });

async function readJsonObject(req) {
  // Size first, then media type, then JSON: the same order for POST and PATCH.
  const declared = req.headers['content-length'];
  const raw = await readRaw(req);
  if (raw === null || (declared && /^\d+$/.test(declared) && Number(declared) > MAX_REQUEST_BYTES)) {
    throw new ApiError(413, 'payload_too_large', 'request body is over 64 KB');
  }

  const [media, ...params] = String(req.headers['content-type'] || '').split(';');
  if (media.trim().toLowerCase() !== 'application/json') {
    throw new ApiError(415, 'unsupported_media_type', 'Content-Type must be application/json');
  }
  for (const p of params) {
    const eq = p.indexOf('=');
    if (eq < 0) continue;
    const key = p.slice(0, eq).trim().toLowerCase();
    const value = p.slice(eq + 1).trim().replace(/^"|"$/g, '').toLowerCase();
    if (key === 'charset' && value !== 'utf-8' && value !== 'utf8') {
      throw new ApiError(415, 'unsupported_media_type', 'charset must be utf-8');
    }
  }

  let data;
  try {
    data = JSON.parse(utf8.decode(raw));
  } catch {
    throw new ApiError(400, 'invalid_json', 'request body is not valid JSON');
  }
  if (data === null || typeof data !== 'object' || Array.isArray(data)) {
    throw new ApiError(400, 'invalid_json', 'request body must be a JSON object');
  }
  return data;
}

function validateWrite(data) {
  const unknown = Object.keys(data).filter((k) => k !== 'body');
  if (unknown.length) {
    throw new ApiError(400, 'unknown_field', "request body has fields the contract doesn't define",
      unknown.map((field) => ({ field, issue: 'unknown' })));
  }
  if (!Object.prototype.hasOwnProperty.call(data, 'body')) throw invalid('required', 'body is required');
  const body = data.body;
  if (typeof body !== 'string') throw invalid('type', 'body must be a string');
  if (body.trim() === '') throw invalid('blank', 'body must not be blank');
  // Code points, not UTF-16 units: an emoji is one, each combining mark is one.
  let count = 0;
  for (const _ of body) {
    if (++count > MAX_BODY_CODEPOINTS) throw invalid('too_long', 'body must be at most 280 characters');
  }
  if (body.includes('\u0000')) throw invalid('invalid_char', 'body must not contain U+0000');
  // A lone surrogate ("\ud800") is legal in JSON text but can't be stored as UTF-8.
  if (!body.isWellFormed()) throw invalid('invalid_char', 'body must be valid Unicode');
  return body;
}

// ---------------------------------------------------------------------------
// Database
// ---------------------------------------------------------------------------
// Ordered and append-only. Every step is idempotent, so replicas starting together may
// both run one; `migrations` records what has been applied.
const MIGRATIONS = [
  {
    version: 1,
    async up(db) {
      // The ID counter. $setOnInsert never resets an existing counter.
      try {
        await db.collection('counters').updateOne(
          { _id: 'messages' }, { $setOnInsert: { seq: 0 } }, { upsert: true });
      } catch (e) {
        if (e.code !== 11000) throw e; // the other replica inserted it first
      }
      await db.collection('messages').createIndex({ created_at: 1 });
    },
  },
];

async function migrate(db) {
  const applied = new Set((await db.collection('migrations').find({}).toArray()).map((d) => d._id));
  for (const m of MIGRATIONS) {
    if (applied.has(m.version)) continue;
    await m.up(db);
    await db.collection('migrations').updateOne(
      { _id: m.version }, { $setOnInsert: { applied_at: new Date() } }, { upsert: true });
    console.log(`applied migration ${m.version}`);
  }
}

async function connectAndMigrate(timeoutMs = 90_000) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    try {
      await client.connect();
      const db = client.db();
      await db.command({ ping: 1 });
      await migrate(db);
      messages = db.collection('messages');
      counters = db.collection('counters');
      return;
    } catch (e) {
      if (Date.now() > deadline) throw e;
      console.error(`database not ready (${e.name}); retrying`);
      await new Promise((r) => setTimeout(r, 1000));
    }
  }
}

async function nextId() {
  const doc = await counters.findOneAndUpdate(
    { _id: 'messages' }, { $inc: { seq: 1 } }, { returnDocument: 'after' });
  if (!doc) throw new Error('id counter missing');
  return Number(doc.seq);
}

// ---------------------------------------------------------------------------
// App
// ---------------------------------------------------------------------------
const app = express();
app.disable('x-powered-by');
app.set('etag', false);

app.use((req, res, next) => {
  res.set('X-Content-Type-Options', 'nosniff');
  next();
});

app.get('/healthz', (req, res) => res.json({ status: 'ok' }));

const methodNotAllowed = () => {
  throw new ApiError(405, 'method_not_allowed', 'method not allowed');
};

app.route('/messages')
  .post(async (req, res) => {
    const body = validateWrite(await readJsonObject(req));
    const [id, now] = await Promise.all([nextId(), clockNow()]);
    const doc = { _id: id, body, created_at: now, updated_at: now };
    await messages.insertOne(doc);
    res.status(201).location(`/messages/${id}`).json(toMessage(doc));
  })
  .all(methodNotAllowed);

app.route('/messages/:id')
  .get(async (req, res) => {
    const doc = await messages.findOne({ _id: parseId(req.params.id) });
    if (!doc) throw notFound();
    res.json(toMessage(doc));
  })
  .patch(async (req, res) => {
    const id = parseId(req.params.id);
    const body = validateWrite(await readJsonObject(req));
    const now = await clockNow();
    const doc = await messages.findOneAndUpdate(
      { _id: id }, { $set: { body, updated_at: now } }, { returnDocument: 'after' });
    if (!doc) throw notFound();
    res.json(toMessage(doc));
  })
  .delete(async (req, res) => {
    const { deletedCount } = await messages.deleteOne({ _id: parseId(req.params.id) });
    if (!deletedCount) throw notFound();
    res.status(204).end();
  })
  .all(methodNotAllowed);

app.use(() => {
  throw new ApiError(404, 'not_found', 'not found');
});

// eslint-disable-next-line no-unused-vars
app.use((err, req, res, next) => {
  if (res.headersSent) {
    res.destroy();
    return;
  }
  if (err instanceof ApiError) {
    sendError(res, err.status, err.code, err.message, err.details);
  } else if (err instanceof URIError) {
    // A path ID that can't even be percent-decoded is just another malformed ID.
    sendError(res, 404, 'not_found', 'not found');
  } else {
    console.error(`unhandled error: ${err && err.name}`);
    sendError(res, 500, 'internal', 'internal error');
  }
});

// ---------------------------------------------------------------------------
// Start and stop
// ---------------------------------------------------------------------------
async function main() {
  await connectAndMigrate();
  const server = app.listen(PORT, '0.0.0.0', () => console.log(`listening on ${PORT}`));
  server.keepAliveTimeout = 65_000; // longer than nginx's upstream keepalive
  const stop = () => {
    server.close(() => client.close().finally(() => process.exit(0)));
    setTimeout(() => process.exit(0), 5000).unref();
  };
  process.on('SIGTERM', stop);
  process.on('SIGINT', stop);
}

main().catch((e) => {
  console.error(`startup failed: ${e && e.name}`);
  process.exit(1);
});

"""D1: top up a stack's messages to a stage's seed target through the public API.

Reads `stages/NN/seed/spec.yaml`; a stage without one inherits the nearest earlier stage's.

```yaml
messages:
  target_total: 100000        # tops up whatever is already there
  span: 365d                  # spread created_at across this much time before "now"
  batch: 500                  # clock frozen within a batch, moved between batches
  body: { generator: corpus, lengths: [5, 280], emoji_rate: 0.05 }
  concurrency: 32
```

**Counting what's there.** Stage 1 has no list endpoint and stage 2's list has no
count, so the API can't always say how many messages exist. The seeder therefore keeps
its own count in `runs/<stack>/seed_state.json` (next to `endpoints.json`, so it lives
as long as the stack). When the list does report a count (`page.total`, stage 3 on),
that is read too, and the larger of the two is "what's there". Taking the max means an
app that under-reports its total can't make the seeder overshoot its own past work, and
messages written by others (ledger, load tests) count once the API can see them.

**Timestamps.** Before seeding, the seeder reads the clock (`T0`, never earlier than any
timestamp the API has returned). Batch i is created with the clock frozen at an explicit
time inside `[T0 - span, T0)`, oldest first. Afterwards the clock is put back where it
would have been without seeding: frozen at its old value if it was frozen, otherwise
frozen at `T0 + elapsed` and resumed. So it never reads earlier than before seeding.
"""
from __future__ import annotations

import asyncio
import json
import math
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import yaml

from theseus.data.clock import ClockAdmin, format_ms

DEFAULTS = {"span": "30d", "batch": 500, "concurrency": 32,
            "body": {"generator": "corpus", "lengths": [5, 280], "emoji_rate": 0.0}}
STATE_FILE = "seed_state.json"
MAX_FAIL_RATE = 0.01


# ------------------------------------------------------------------ spec
@dataclass
class MessagesSpec:
    target_total: int
    span_ms: int
    batch: int
    concurrency: int
    lengths: tuple[int, int]
    emoji_rate: float
    source: str = ""
    raw: dict = field(default_factory=dict)


_UNITS = {"ms": 1, "s": 1000, "m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 7 * 86_400_000}


def parse_span(v) -> int:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return int(v * 1000)  # bare number: seconds
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h|d|w)\s*", str(v))
    if not m:
        raise ValueError(f"bad span {v!r}: use e.g. 365d, 12h, 90m")
    return int(float(m.group(1)) * _UNITS[m.group(2)])


def find_spec(stage_dir: Path) -> Path | None:
    """The stage's seed spec, or the nearest earlier stage's (stages sort by their NN- prefix)."""
    stage_dir = Path(stage_dir)
    own = stage_dir / "seed" / "spec.yaml"
    if own.exists():
        return own
    stages = sorted(p for p in stage_dir.parent.iterdir() if p.is_dir() and re.match(r"\d+", p.name))
    earlier = [p for p in stages if p.name < stage_dir.name]
    for p in reversed(earlier):
        if (p / "seed" / "spec.yaml").exists():
            return p / "seed" / "spec.yaml"
    return None


def load_spec(stage_dir: Path) -> MessagesSpec | None:
    path = find_spec(stage_dir)
    if path is None:
        return None
    doc = yaml.safe_load(path.read_text()) or {}
    m = doc.get("messages")
    if not isinstance(m, dict) or "target_total" not in m:
        raise ValueError(f"{path}: needs messages.target_total")
    body = {**DEFAULTS["body"], **(m.get("body") or {})}
    if body.get("generator", "corpus") != "corpus":
        raise ValueError(f"{path}: unknown body generator {body['generator']!r}")
    lo, hi = (int(x) for x in body["lengths"])
    if not 1 <= lo <= hi <= 280:
        raise ValueError(f"{path}: body.lengths must satisfy 1 <= lo <= hi <= 280")
    spec = MessagesSpec(
        target_total=int(m["target_total"]),
        span_ms=parse_span(m.get("span", DEFAULTS["span"])),
        batch=int(m.get("batch", DEFAULTS["batch"])),
        concurrency=int(m.get("concurrency", DEFAULTS["concurrency"])),
        lengths=(lo, hi),
        emoji_rate=float(body.get("emoji_rate", 0.0)),
        source=str(path),
        raw=m,
    )
    if spec.target_total < 0 or spec.batch < 1 or spec.concurrency < 1 or spec.span_ms < 1:
        raise ValueError(f"{path}: target_total >= 0, batch >= 1, concurrency >= 1, span > 0")
    return spec


# ------------------------------------------------------------------ bodies
WORDS = ["the", "a", "to", "and", "of", "in", "is", "it", "you", "that", "for", "on", "was", "with", "he", "as", "I", "his", "they", "be", "at", "one", "have", "this", "from", "or", "had", "by", "hot", "word", "but", "what", "some", "we", "can", "out", "other", "were", "all", "there", "when", "up", "use", "your", "how", "said", "an", "each", "she", "which", "do", "their", "time", "if", "will", "way", "about", "many", "then", "them", "write", "would", "like", "so", "these", "her", "long", "make", "thing", "see", "him", "two", "has", "look", "more", "day", "could", "go", "come", "did", "number", "sound", "no", "most", "people", "my", "over", "know", "water", "than", "call", "first", "who", "may", "down", "side", "been", "now", "find", "any", "new", "work", "part", "take", "get", "place", "made", "live", "where", "after", "back", "little", "only", "round", "man", "year", "came", "show", "every", "good", "me", "give", "our", "under", "name", "very", "through", "just", "form", "sentence", "great", "think", "say", "help", "low", "line", "differ", "turn", "cause", "much", "mean", "before", "move", "right", "boy", "old", "too", "same", "tell", "does", "set", "three", "want", "air", "well", "also", "play", "small", "end", "put", "home", "read", "hand", "port", "large", "spell", "add", "even", "land", "here", "must", "big", "high", "such", "follow", "act", "why", "ask", "men", "café", "naïve", "résumé", "coöperate", "Zürich", "São", "Paulo", "Москва", "привет", "東京", "日本語", "こんにちは", "서울", "안녕", "مرحبا", "שלום", "नमस्ते", "Ελλάδα", "λόγος", "ğüşıöç", "łódź", "smörgåsbord", "jalapeño", "crème", "brûlée"]
EMOJI = ["😀", "😂", "🥲", "😍", "🤔", "🙃", "🔥", "✨", "🎉", "👍", "🙏", "💯", "🚀", "☕", "🌍",
         "❤️", "👩‍💻", "🏳️‍🌈", "👍🏽", "🇯🇵", "🐍", "🍕", "⚽", "🎶"]


def make_body(rng: random.Random, lengths: tuple[int, int], emoji_rate: float) -> str:
    """A message of `lengths[0]..lengths[1]` code points: words, some non-ASCII, emoji at
    `emoji_rate` per token. Never blank, never contains U+0000."""
    lo, hi = lengths
    target = rng.randint(lo, hi)
    parts: list[str] = []
    n = 0
    while n < target:
        tok = rng.choice(EMOJI) if rng.random() < emoji_rate else rng.choice(WORDS)
        if parts:
            tok = " " + tok
        parts.append(tok)
        n += len(tok)
    s = "".join(parts)[:target]
    while len(s) < lo:  # only possible if truncation left too little; pad with letters
        s += rng.choice("abcdefghijklmnopqrstuvwxyz")
    if not s.strip():
        s = "x" * max(lo, 1)
    return s


# ------------------------------------------------------------------ counting
def read_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def write_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(path)


def api_total(client: httpx.Client) -> int | None:
    """`page.total` from GET /messages?limit=1 if the app reports one, else None."""
    try:
        r = client.get("/messages", params={"limit": 1})
        if r.status_code != 200:
            return None
        page = r.json().get("page")
        t = page.get("total") if isinstance(page, dict) else None
        return t if isinstance(t, int) and not isinstance(t, bool) and t >= 0 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None


# ------------------------------------------------------------------ seeding
def write_summary(out_dir: Path, summary: dict) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "seed.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))


class SeedError(RuntimeError):
    pass


def batch_times(t0_ms: int, span_ms: int, n_batches: int) -> list[int]:
    """Evenly spaced, increasing, all in [t0 - span, t0)."""
    if n_batches <= 0:
        return []
    step = span_ms / n_batches
    return [t0_ms - span_ms + int(i * step) for i in range(n_batches)]


async def _post_batch(client: httpx.AsyncClient, bodies: list[str], concurrency: int,
                      retries: int = 4) -> tuple[int, int, list[str]]:
    """POST every body; returns (created, failed, sample errors)."""
    sem = asyncio.Semaphore(concurrency)
    created = failed = 0
    errors: list[str] = []

    async def one(body: str) -> None:
        nonlocal created, failed
        async with sem:
            last = ""
            for attempt in range(retries + 1):
                try:
                    r = await client.post("/messages", json={"body": body})
                    if r.status_code == 201:
                        created += 1
                        return
                    last = f"{r.status_code} {r.text[:200]}"
                    if r.status_code < 500 and r.status_code != 429:
                        break  # a 4xx won't get better
                except httpx.HTTPError as e:
                    last = f"{type(e).__name__}: {e}"
                await asyncio.sleep(0.2 * (attempt + 1))
            failed += 1
            if len(errors) < 10:
                errors.append(last)

    await asyncio.gather(*(one(b) for b in bodies))
    return created, failed, errors


def run_seed(lb: str, clock_admin: str, spec: MessagesSpec, state_path: Path, out_dir: Path,
             rng: random.Random, app_transport=None, clock_transport=None) -> dict:
    """Seed and return the summary written to out_dir/seed.json."""
    t_start = time.monotonic()
    state = read_state(state_path)
    seeded_before = int(state.get("seeded", 0))
    with httpx.Client(base_url=lb, timeout=30, transport=app_transport) as c:
        total = api_total(c)
    existing = max(seeded_before, total or 0)
    n = max(0, spec.target_total - existing)
    summary = {"spec": spec.source, "target_total": spec.target_total, "seeded_before": seeded_before,
               "api_total": total, "existing": existing, "to_create": n, "created": 0, "failed": 0,
               "batches": 0, "errors": []}
    if n == 0:
        summary["seconds"] = round(time.monotonic() - t_start, 3)
        write_summary(out_dir, summary)
        return summary

    clock = ClockAdmin(clock_admin, transport=clock_transport)
    before = clock.state()
    t0 = clock.now_ms()  # >= every timestamp the API has returned so far
    t0_mono = time.monotonic()
    n_batches = math.ceil(n / spec.batch)
    times = batch_times(t0, spec.span_ms, n_batches)
    summary.update(clock_before=before, batches=n_batches, first_batch_at=format_ms(times[0]),
                   last_batch_at=format_ms(times[-1]))
    created = failed = 0
    try:
        async def go():
            nonlocal created, failed
            limits = httpx.Limits(max_connections=spec.concurrency, max_keepalive_connections=spec.concurrency)
            async with httpx.AsyncClient(base_url=lb, timeout=30, limits=limits,
                                         transport=app_transport) as ac:
                left = n
                for at in times:
                    k = min(spec.batch, left)
                    bodies = [make_body(rng, spec.lengths, spec.emoji_rate) for _ in range(k)]
                    clock.freeze(at)
                    c_ok, c_bad, errs = await _post_batch(ac, bodies, spec.concurrency)
                    created += c_ok
                    failed += c_bad
                    left -= k
                    summary["errors"].extend(errs[: max(0, 10 - len(summary["errors"]))])
                    write_state(state_path, {**state, "seeded": seeded_before + created})
                    if c_ok == 0:
                        raise SeedError(f"a whole batch of {k} creates failed: {errs[:3]}")

        asyncio.run(go())
    finally:
        # Put the clock back where it would be had nobody touched it.
        elapsed = int((time.monotonic() - t0_mono) * 1000)
        if before.get("frozen"):
            clock.freeze(t0)
        else:
            clock.freeze(t0 + elapsed)
            clock.resume()
        summary["clock_after"] = clock.state()
        clock.close()
        summary.update(created=created, failed=failed)
        summary["seconds"] = round(time.monotonic() - t_start, 3)
        summary["rate_per_s"] = round(created / max(summary["seconds"], 1e-9), 1)
        write_state(state_path, {**state, "seeded": seeded_before + created,
                                 "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        write_summary(out_dir, summary)
    if failed > MAX_FAIL_RATE * n:
        raise SeedError(f"{failed} of {n} creates failed: {summary['errors'][:3]}")
    return summary

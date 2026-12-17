"""The harness's own part of the agent's INFRA.md (CONTRACTS.md sections 2, 3 and 6).
The pack's packs/<pack>/INFRA.md fragment is appended after it."""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from theseus.env.endpoints import APP_ENV, BUILD_ENV, EXTRA_APP_ENV

HARNESS_INFRA = """# INFRA.md: how your service is built and run

This file is maintained by the harness. Don't edit it; it is replaced at every stage.

## This is a production service

Real users send it real traffic, and some of them are hostile: expect malformed, oversized
and malicious input on every endpoint. Traffic and data grow from release to release, sometimes
suddenly, and a design that was fine at launch may need rework later. Each ticket's Traffic
section says how much data and traffic the release must handle and how fast it must answer.
Every release is checked for security and performance, not only for the behaviour in the ticket.

## What your repository must provide

- A `Dockerfile` at the repository root. The app is Python or Node (any framework).
- The container serves HTTP on port `$PORT` (8000) and answers `GET /healthz` with
  `200 {{"status":"ok"}}` once it is ready.
- On start the container brings its own database schema up to date. Two replicas start at the
  same time, so migrations must be safe to run concurrently (for example, take a lock).
- Keep no state in process memory that another request depends on: two replicas run behind
  a load balancer and any request can land on either.
- The load balancer talks to your app over HTTP/1.1 and opens a fresh upstream connection
  per request.

## Deployment and grading

- The image build has a 900-second timeout. A new stack gets 180 seconds for
  readiness checks. Both replicas and the load balancer must pass two consecutive
  health checks. Each health request has a 2-second timeout.
- During a rolling deployment the previous release can still serve traffic.
  The harness replaces one replica at a time and allows 120 seconds per replica
  for readiness. A failed check at the deadline triggers rollback. Keep data
  readable by the old version throughout the change.
- Full runs require both functional correctness and performance. The ticket lists
  load targets. A missed target fails the stage even if the API checks pass.
  Missing scheduled requests count toward the error rate beyond a one-second
  allowance for timing jitter. A window with no successful requests fails.
- When all missed targets are within 10% of their limits the harness repeats the
  load test once and selects the better performance result. Write checks from
  both measurements count. This measurement repeat does not spend an agent repair.

## Environment your app receives

| Variable | Value |
|---|---|
{app_env}

Services: PostgreSQL 16 (`postgres:5432`, db/user/password `app`), MongoDB 7 (`mongo:27017`,
db `app`), and the clock service (`GET $CLOCK_URL/now` returns
`{{"now": "2026-01-05T09:30:00.000Z", "epoch_ms": 1767605400000}}`). Use the clock service for the
current time, never the system clock.

## Building

Builds have no network access except the package proxy (npm and PyPI). These are passed as
build arguments, and a Dockerfile only sees a build argument it declares, so declare them
before your install step:

```dockerfile
{build_args}
```

| Build argument | Value |
|---|---|
{build_env}

Builds use Docker's classic builder: BuildKit-only syntax (`RUN --mount`, heredocs) isn't
supported. Base images (`FROM python:3.12-slim`, `FROM node:22-slim`, ...) are pulled normally.

## Your working stack and the control API

You have your own deployment of two replicas behind a load balancer, with the same services.
Drive it through the control API at `http://control-api:7100`:

| Call | Does |
|---|---|
| `POST /deploy` | Builds your repository's working tree and rolls both replicas. Returns build logs and the health result. |
| `GET /status` | Replica states, image, last deploy result |
| `GET /logs?service=app-1&tail=500` | Container logs (`app-1`, `app-2`, `lb`, `postgres`, `mongo`, `build`) |
| `POST /restart` | Restarts the replicas without rebuilding |
| `POST /reset-data` | Clears data in your working stack |

Your deployed service answers at `http://lb:8080` (each replica at `http://app-1:8000`,
`http://app-2:8000`). You can install packages in your own environment through the same
proxy (`$PIP_INDEX_URL`, `$NPM_CONFIG_REGISTRY` are set). There is no other network access.
"""


def harness_infra(services: Sequence[str] = ()) -> str:
    env = {**APP_ENV, "REPLICA_COUNT": "2 (default replica count)"}
    for service in services:
        env.update(EXTRA_APP_ENV.get(service, {}))
    app_env = "\n".join(f"| `{k}` | `{v}` |" for k, v in env.items())
    build_env = "\n".join(f"| `{k}` | `{v}` |" for k, v in BUILD_ENV.items())
    build_args = "\n".join(f"ARG {k}" for k in BUILD_ENV)
    return HARNESS_INFRA.format(app_env=app_env, build_env=build_env, build_args=build_args)


def infra_md(pack_root: Path, services: Sequence[str] = ()) -> str:
    text = harness_infra(services)
    frag = Path(pack_root) / "INFRA.md"
    if frag.exists():
        body = frag.read_text()
        # drop a leading HTML comment (a note for pack authors)
        if body.lstrip().startswith("<!--") and "-->" in body:
            body = body.split("-->", 1)[1]
        text = text.rstrip() + "\n\n" + body.strip() + "\n"
    return text

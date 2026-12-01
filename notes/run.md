# run session notes

Branch `run`. Owns `theseus/orchestrator/**`, `theseus/agents/**` (bodies of `api.py`),
`theseus/report/**`, `theseus/metrics/**`, `theseus/cli/{run,report,agent}.py`,
`docker/agent/**`, `docker/model-proxy/**`, `schemas/agent-profile.schema.json`, `tests/run/**`.

## Status

| Task | State | Verified by |
|---|---|---|
| R1 orchestrator | done | `tests/run/test_orchestrator.py` (fake steps); real Docker: reference run stages 1-3, Horizon 3 (below) |
| R2 adapters | done | reference: the real run; external: real stage-1 run with a hand-written DONE (below) |
| R3 profile runner | done (claude_code verified end to end through the proxy; codex up to container start) | `theseus agent check claude_code`, `tests/run/test_r6_docker.py`, host-mode experiment (below) |
| R6 model proxy | done | `tests/run/test_proxy.py` (10 unit tests), `tests/run/test_r6_docker.py` fake and live |
| R4 static metrics | done | values in `results/NN.json` `static` of the real run |
| R5 reporter | done | `runs/rn-ref3/report.html`, `report.json` |

RESULTS_PLACEHOLDER

## Design decisions

### Lifecycle (theseus/orchestrator/lifecycle.py)

* All side effects go through `theseus.orchestrator.steps.Steps` (stacks, grader,
  data/load APIs, agent, static). Tests pass a fake. A step that raises is recorded in
  `stages/NN/steps.json` (`ok | failed | skipped | unavailable`, seconds, message,
  traceback) and the stage goes on "as far as it got". `Unavailable` (data/load API still a
  stub and no stand-in) records `unavailable` and doesn't fail the stage.
* Stand-ins while the data branch isn't merged (`theseus/orchestrator/standins.py`, each use
  listed under `fallbacks` in steps.json and shown in the report): `write_ledger` (60
  Twitter messages per stage through the API, 10 edited, 10 deleted, per-stage keys,
  seeded RNG, appends) and `rollout` (plain `rolling_deploy`, no background traffic,
  `traffic: "none"`). `seed` and `load.run` have no stand-in: `--no-seed`/`--no-load` skip
  them, otherwise they show as `unavailable`.
* Stage 1 has no production yet: step 7 is `env.up(<run>-production, image, production)`
  (recorded as `rolled_out`, `first_deploy: true`). Later stages call `data.rollout`.
  rollout.json: whatever `data.rollout` wrote to `stages/NN/rollout.json` (it gets
  `out_dir=stages/NN`), updated with the `RolloutResult` fields; `traffic` is kept
  (background | none | unavailable) and shown in the report.
* Working stack only for agents that use it (not `reference`): before `up` the orchestrator
  writes `runs/<run>-working/agent_repo.txt` (the control API reads it). Its image is the
  last image production runs, or a placeholder (`docker/hello`) at stage 1.
* At most two stacks up: working+production during the agent, clean+production during
  grading (the fake asserts this). Production goes down at the end unless `--keep-production`.
* Step 8 grades `persistence` against production with `ledger.jsonl`, then writes this
  stage's records. Step 8-10 run only if the new image rolled out.
* Pass rule (`stage_verdict`): the grader's own verdict function (clean healthy, no
  critical failure, feature >= 90%, regression >= 95%, retirement and persistence 100%, no
  lost writes, any grader error -> `error`) plus `deploy.production == "rolled_out"`.
  Load thresholds and contract violations don't gate.
* Horizon = the last stage of the unbroken run of passes that starts at the first stage
  run. For a continuous run that's the number of consecutive passes from stage 1; for a
  forked start from N it's N-1 plus the passes from N (so it stays a stage number, as the
  main spec defines Horizon). `--keep-going` runs later stages but doesn't change Horizon.
* Commits: `theseus: stage NN ticket` (TICKET.md, openapi.yaml, INFRA.md), `theseus: stage
  NN submission` (always, `--allow-empty`); the short hash goes into results.
* INFRA.md = the harness part (`theseus/orchestrator/infra.py`: build contract, env vars,
  build args to declare, classic builder, control API, hosts) + the pack's `INFRA.md`
  fragment (leading HTML comment dropped). Rewritten at every stage.
* Checkpoint (step 12): `env.snapshot(prod, "stage-NN")`, moved to `checkpoints/NN/`, plus
  a copy of the ledger at that point and `runs/<prod>/seed_state.json` (the data seeder's
  count; without it a fork would seed the full target again).

### Forked start (`--from N`)

The reference checkpoint comes from a **reference checkpoint cache**:
`runs/_refcheckpoints/<pack>/<NN>-<digest>/{seeded|unseeded}/` with the volume tarballs,
`ledger.jsonl`, `seed_state.json` and `checkpoint.json`. `<digest>` hashes the contents of
`reference/01..NN`, so a changed reference never matches a stale checkpoint.

* Filled automatically: any `--agent reference` run whose stages so far all passed copies
  each stage's checkpoint into the cache (`seeded` unless `--no-seed`).
* Used by `--from N`: looks up stage N-1 (prefers `seeded`), applies `reference/N-1` to the
  repo (commit `theseus: stage NN-1 reference (forked start)`), builds it, brings
  production up with that image, copies the tarballs into
  `runs/<run>-production/snapshots/fork-base/` and `env.restore`s them, copies the ledger and
  `seed_state.json`. Stage N then rolls out onto it like a continuous run.
* Missing: error naming the command that makes one
  (`theseus run <pack> --stages 1-(N-1) --agent reference`), or `--build-reference` runs it
  first as `<run>-ref`.

### Agents (theseus/agents/)

* `api.run_agent` dispatches: `reference` -> `adapters.reference` (working tree := reference/NN,
  keeping `.git`, TICKET.md, openapi.yaml, INFRA.md), `external` -> `adapters.external`,
  otherwise a profile, in a container (`runner.run_container`) or on the host
  (`runner.run_host`, `--unsandboxed`). Each writes `stages/NN/agent/agent.json`.
* Agent container: image `theseus-agent-<profile>:<digest>` from `docker/agent/Dockerfile`
  (node:22-bookworm-slim + git, python3, pip, venv, curl, jq, ripgrep; profile's npm/pip
  packages; user `agent` uid 1001; system git config `safe.directory=*` and an identity).
  `docker run --rm --network <run>-working_default --init --cap-drop ALL
  --security-opt no-new-privileges --cpus/--memory/--pids-limit` (profile `resources`),
  repo at `/work`, a fresh HOME every stage (nothing mounted there). Env: profile `env`,
  the placeholder key, `<base_url_env>=http://model-proxy:8090[+base_url_path]`,
  `PIP_INDEX_URL`, `PIP_TRUSTED_HOST`, `NPM_CONFIG_REGISTRY`, `THESEUS_CONTROL_API`. stdout
  -> `transcript.jsonl`, stderr -> `agent.stderr.log`. The orchestrator polls: exit, the
  proxy's `budget.json` (-> `docker kill`, `stopped=budget`), wall time (-> `stopped=time`).
* Fixed prompt: `theseus/agents/prompt.md` (points at TICKET.md, openapi.yaml, INFRA.md,
  the control API and the LB; tells it to commit and stop).
* Model: profile `model`, overridden by `theseus run --model` (env `THESEUS_AGENT_MODEL`,
  because `run_agent`'s signature is frozen).
* Settled command flags:
  * claude_code: `claude -p "{prompt}" --output-format stream-json --verbose --model {model}
    --dangerously-skip-permissions` (non-root, so the flag is accepted). Env
    `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_AUTOUPDATER=1`,
    `DISABLE_TELEMETRY=1`, `DISABLE_ERROR_REPORTING=1`, `DISABLE_BUG_COMMAND=1`,
    `CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1`. Observed: with these, a `-p` run makes exactly one
    request per model turn to `POST /v1/messages?beta=true` and nothing else (fake upstream log).
  * codex: `codex exec --json --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox
    -m {model} "{prompt}"`, `OPENAI_BASE_URL=http://model-proxy:8090/v1`,
    `OPENAI_API_KEY=theseus-proxy`, `CODEX_HOME=/home/agent/.codex`. Verified only up to
    container start (no OpenAI key); see "codex" below.

### Host mode (`--unsandboxed`), what keeps the tester's setup out

Claude Code (2.1.332), from the profile's `host` section:

* `CLAUDE_CONFIG_DIR=<stage agent dir>/host-config` (fresh, empty): hides `~/.claude`
  (user CLAUDE.md, skills, plugins, agents, settings, auto-memory) and `~/.claude.json`
  (user MCP servers, including claude.ai connectors).
* `--setting-sources project,local`: only the repo's settings files.
* `--strict-mcp-config` with no `--mcp-config`: no MCP servers at all, not even the repo's.
* unset `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_USE_BEDROCK/VERTEX`.
* Auth: with a clean config dir the keychain login isn't found, so the credential comes from
  the profile's env names (`ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`), from the shell or
  `.env`.
* Not used: `--bare` (also drops the repo's own CLAUDE.md and accepts only API keys),
  `--safe-mode` (drops the repo's CLAUDE.md too).

Verified on this Mac against a local fake upstream (no model cost), comparing the request
body Claude Code sent, run in a repo whose CLAUDE.md holds a marker:

| | repo CLAUDE.md | user CLAUDE.md | MCP servers (init) | skills / plugins |
|---|---|---|---|---|
| plain `claude -p` | yes | **yes** | standup + 4 claude.ai connectors | 29 / 3 |
| host-mode flags | yes | no | none | 16 / 3 (all bundled: `@builtin` plugins, Claude Code's own skills) |

Cost in host mode comes from the transcript's `result` event (`modelUsage`, priced from
`prices.yaml`). No proxy, no token or dollar budget, only wall time. Results `official: false`.

## R6: model proxy

`docker/model-proxy/proxy.py` (Starlette + httpx, one file), image
`theseus-model-proxy:<digest>`, started by `theseus/agents/proxyctl.py`:

* Networks: created on its own bridge `<name>-egress`, then `docker network connect --alias
  model-proxy <run>-working_default`. The agent network is `internal: true`, so the agent
  has no route to the model API.
* Credential path: `--tmpfs /run/theseus-cred:size=64k,mode=0700,uid=10001`, then
  `docker exec -i <proxy> sh -c 'umask 077 && cat > /run/theseus-cred/credential'` with the
  value on stdin. Chosen over `-e NAME` because `docker inspect` shows env values. The value
  is never in env, args, labels, mounts, the host's `ps`, or on disk; a restarted proxy
  loses it (by design). The proxy reads it once and caches it in memory.
* Forwarding: only paths under `/v1/`, only to `UPSTREAM` (`https://<model_api.host>`).
  Dropped request headers: authorization, x-api-key, api-key, cookie, x-forwarded-*,
  hop-by-hop, accept-encoding (replaced by `identity` so bodies can be parsed); response
  headers dropped: set-cookie, content-encoding, anthropic-organization-id, hop-by-hop.
  Then for `api_key`: `x-api-key: <key>`; for `subscription_token`: `Authorization: Bearer
  <token>` and `oauth-2025-04-20` appended to the agent's own `anthropic-beta` list;
  openai: `Authorization: Bearer <key>`.
* Metering: every response, parsed incrementally (SSE `message_start` + `message_delta`
  usage for Anthropic, cumulative, last wins; `response.completed` / final chunk `usage` for
  OpenAI, where cached tokens are subtracted from the input count). One line per metered
  request in `meter.jsonl`: ts, path, model, status, stream, input, output, cache_read,
  cache_write (+cache_write_1h), usd, latency_ms, usage_seen. Price lookup: exact id, else
  the longest listed prefix. Haiku 5.5's >100K-prompt rate is applied per request.
* Budget: tokens = input + cache_read + cache_write + output, cumulative (also re-read from
  an existing meter.jsonl if the proxy restarts). Checked before forwarding; once spent every
  request gets `403 permission_error "theseus model proxy: budget exhausted: ..."` and
  `budget.json` is written next to meter.jsonl (the orchestrator polls it). With a dollar
  budget, a model missing from `prices.yaml` is refused (400) rather than run unmetered.
* Logs (stdout, saved to `proxy.log` at stop): method, path, status, model, tokens, usd,
  ms. Never headers or bodies.
* `theseus/agents/prices.yaml`: checked 2026-11-30 against
  platform.claude.com/docs/en/about-claude/pricing and developers.openai.com/api/docs/pricing
  (neither page has a date).

### R6 results (real Docker, this Mac)

R6_PLACEHOLDER

## Proposed contract changes (not applied)

1. CONTRACTS.md section 12: say how the credential reaches the proxy (tmpfs + `docker exec -i`
   stdin, not `-e`), since `docker inspect` exposes env values.
2. Section 12: `run_agent` has no model parameter; the model is the profile's default,
   overridden by `THESEUS_AGENT_MODEL` (set by `theseus run --model`). Consider adding
   `model: str | None = None` to the signature.
3. Section 13: add `stages/NN/steps.json` (per-step status) and `checkpoints/NN/ledger.jsonl`,
   `checkpoints/NN/seed_state.json`; and the reference checkpoint cache
   `runs/_refcheckpoints/<pack>/<NN>-<digest>/{seeded,unseeded}/`.
4. Section 13: `stages/NN/rollout.json` is written by `data.rollout` (with `traffic`) and
   completed by the orchestrator; `data.rollout` gets `out_dir = stages/NN`.
5. Section 12: the proxy's budget response is `403 permission_error`. (Claude Code shows it as
   "Failed to authenticate. API Error: 403 ..." and exits; 429 would make it retry with backoff.)
6. Results schema: `cost` could carry `cache_read`/`cache_write` tokens separately;
   today `tokens_in` = input + cache_read + cache_write.

## Outside my paths

* `theseus/cli/__init__.py`: added `run`, `report`, `agent` to the area list (one line;
  nobody owns this file in CONTRACTS.md section 1).
* `pyproject.toml`: new `run` extra (lizard, jinja2, starlette, uvicorn, pytest); `uv.lock` updated.

## Durable gotchas

* Docker Desktop's DNS here can't resolve `deb.debian.org` (NXDOMAIN inside containers while
  the host resolves it); `ftp.us.debian.org` works. `docker/agent/Dockerfile` falls back to it
  (`apt-get update --error-on=any` first, since a plain `apt-get update` exits 0 on fetch errors).
* Debian images already have a user named `proxy` (uid 13): `useradd proxy` fails with exit 9.
* A Typer app whose callback takes a positional argument (`theseus run <pack> --stages ...`)
  needs `context_settings={"allow_interspersed_args": True}`; otherwise Click treats the options
  after the positional as a sub-command and reports "Missing option".
* Claude Code's stream-json `assistant` events carry the usage of `message_start` (output
  tokens so far), not the final count; compare the proxy's meter with the `result` event.
* Claude Code treats a 403 from the API as an auth failure and exits at once, which is what
  the budget cutoff wants.

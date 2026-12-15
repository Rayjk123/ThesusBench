# env session notes

Branch `env`. Owns `theseus/env/**`, `theseus/clock/**`, `theseus/control_api/**`,
`theseus/cli/env.py`, `tests/env/**`, `docker/**`.

## Status

| Task | State | Verified by |
|---|---|---|
| E2 clock service | done | `uv run pytest tests/env/test_clock.py` (11 unit tests); live through `test_stack.py::test_now_proxy_follows_clock_admin` and `test_isolation.py::test_clock_admin_refused` |
| E1 stack template | done | `uv run theseus env up --stack envdev-a` then `uv run theseus env status` (2 replicas healthy, LB round robin seen through `/whoami`); `tests/env/test_stack.py` |
| api.py (all functions) | done | `tests/env/test_stack.py` (up, endpoints, kill/start, restart_all, snapshot/restore, rolling deploy + rollback), `tests/env/test_build.py` |
| CLI `theseus env up/down/status/deploy` (+ `pkg-proxy up/down/status`) | done | manual runs, see below |
| E5 control API | done | `tests/env/test_control_api.py` (8 unit tests with a fake stack, 1 end-to-end from a container on the working network) |
| E6 package proxy | done | `tests/env/test_build.py`, `test_isolation.py::test_pip_install_through_proxy_is_logged`, `::test_npm_install_through_proxy` |
| Layer 3 isolation | done | `tests/env/test_isolation.py` (11 tests) |
| E4 checkpoints / empty snapshot | primitives only (`snapshot`/`restore`) | orchestrator wiring is R1's job |

Last full run: `uv run pytest tests/env -q` -> see the bottom of this file.

## Design

### Stack layout (theseus/env/compose.py)

One Compose project per stack, project name = stack name, files in `runs/<stack>/`
(`compose.yaml`, `conf/`, `spec.json`, `endpoints.json`, `env-events.jsonl`).

* `<stack>_default` is **`internal: true`**. lb, app-1, app-2, postgres, mongo,
  clock, and the gateway's inner side. Internal networks have no route out: no
  internet, no host, no `host.docker.internal` (the name doesn't even resolve), no
  other stack.
* Docker does not publish ports for a container that is only on internal networks
  (checked: `docker compose port` gives `:0`). So one extra container, **`gateway`**
  (nginx stream + http), sits on both `<stack>_default` and a plain bridge
  `<stack>_pub`, and is the only container that publishes ports, all on
  `127.0.0.1:<free port>`. It forwards to lb:8080, app-N:8000, postgres, mongo and
  clock:7001.
  * Its published listeners bind only to its `_pub` IP (the entrypoint resolves its
    own per-network aliases `gw-pub` / `gw-int` and fills them into the nginx
    config), so they are not reachable from the app network.
  * Host ports are chosen by binding `127.0.0.1:0` in Python, then written into
    the compose file as fixed ports, so they don't change when containers restart.
    On "port already allocated" `up` picks new ports and retries (3 times).
* **Clock admin**: the clock listens on 7001 on the app network too (one process,
  two uvicorn servers), but every admin call needs `X-Clock-Admin-Token`. The token
  is random per stack, known only to the clock and the gateway, which injects it.
  From the app network `clock:7001` answers **403**.
* **Working stacks**: the gateway also listens on its app-network IP :7100 with the
  alias `control-api` and proxies to the control API process on the host
  (`host.docker.internal:<port>`; plus `extra_hosts: host-gateway` for Linux).
* Replicas: `cpus: 1`, `mem_limit`/`memswap_limit: 512m`, `pids_limit: 512`,
  `init: true` (tini, so SIGTERM stops a Python/Node PID 1 fast),
  `no-new-privileges`, `restart: unless-stopped` (a `docker kill` counts as a manual
  stop, so a killed replica stays down until `start_replica`).
* LB: nginx 1.29 round robin over `app-N:8000 resolve`, passive health
  (`max_fails=2 fail_timeout=3s`, `proxy_next_upstream error timeout http_502
  http_503 http_504`, 2 tries). Two failures are required before nginx ejects a
  peer, so a single connection failure on the survivor does not eject it during
  a replica outage. nginx does not retry POST or PATCH once sent.
* **nginx re-resolution gotcha**: a recreated replica gets a new IP and nginx's
  `resolve` keeps hitting the old address for a while (connect timeouts, then "no
  live upstreams" = 502s; seen as ~30 502s in one rolling deploy). Fixes, all
  needed for a zero-error rolling deploy under a 20 req/s hammer:
  1. Drain: before recreating a replica, lb.conf marks it `down` and the LB is
     reloaded (graceful), then 0.5 s for in-flight requests. After it's healthy it is
     put back and the LB reloaded again (which also re-resolves its IP).
  2. The gateway's LB port uses an HTTP proxy. Client keep-alive terminates there,
     and the gateway and LB open a fresh upstream connection per request. This
     avoids reusing a socket while an LB worker reloads or an app closes idle sockets.
  3. The gateway itself is never reloaded (that would close clients' keep-alive
     connections); its replica/db ports are streams with `resolver valid=1s`.
  4. lb.conf is rewritten in place (same inode), because it is a bind mount.

### Docker access (theseus/env/dockercli.py)

Everything goes through the `docker` CLI, not the SDK: on this Mac
`/var/run/docker.sock` points at **another user's** Docker Desktop socket, and the
SDK reads that. And every docker call runs with `DOCKER_CONFIG=runs/.docker-config`
(credential-free) and `DOCKER_HOST` pinned to the active context: Docker Desktop's
`credsStore: desktop` calls the macOS keychain on every pull/build and **hangs
forever when the keychain is locked** (unattended run). That hang also blocked the
legacy builder. `THESEUS_DOCKER_KEEP_CONFIG=1` opts out.

### Builds (stack.build_image)

* Classic builder (`DOCKER_BUILDKIT=0 docker build --network <pkgproxy>_build`).
  It is the only builder that puts RUN steps on a user-defined (internal) network
  while the daemon still pulls `FROM` images normally. BuildKit's docker driver only
  offers default/none/host; the docker-container driver would need a registry mirror
  for base images (possible follow-up).
* Build args: `PIP_INDEX_URL`, `NPM_CONFIG_REGISTRY` (from `BUILD_ENV`) and
  `PIP_TRUSTED_HOST=pkg-proxy`. A Dockerfile only sees them if it declares `ARG`.
* Fallback: if the proxy can't be started, or `THESEUS_BUILD_MODE=plain`, a plain
  BuildKit build with normal network. Every build appends `{mode: restricted|plain,
  ...}` to `runs/_builds.jsonl`.
* Caveats: the classic builder is deprecated and doesn't support BuildKit-only
  syntax (`RUN --mount`, heredocs). Layer cache is shared with plain builds, so a
  layer built earlier with full network could be reused.

### Package proxy (theseus/env/pkgproxy.py, docker/pkgproxy/)

Compose project `theseus-pkgproxy` (tests use `envdev-pkgproxy`, env
`THESEUS_PKGPROXY_PROJECT`). Verdaccio 6 (uplink npmjs, publish and sign-up
disabled) and devpi-server 6 (`root/pypi` mirror, `--restrict-modify root`) on an
`upstream` bridge; an nginx `front` on `upstream` + the internal `build` network,
and attached to each stack's app network with alias `pkg-proxy` (`docker network
connect`, done by `up` when the proxy runs; `up` of a working stack starts it).
Every request is logged to `runs/_pkgproxy/<project>/logs/installs.log`.
No allowlist. Cache freezing (for published runs) is not done.

### Snapshots

`snapshot`: stop postgres+mongo, `tar czf` each named volume with an
`alpine:3.20` helper (`--network none`) into `runs/<stack>/snapshots/<name>/`,
start them again. `restore`: stop replicas (1s grace) and services, wipe and untar,
start services, wait for their healthchecks, start replicas, reload proxies, wait
healthy. Snapshots survive `down` (only compose/conf/spec/endpoints are removed).
Measured on hello: snapshot ~5s; restore ~16s before replicas got `init: true` and a
1s stop grace, 7.2s after (mostly Mongo start + `mongosh` healthcheck).

### Other API semantics worth knowing

* `restart_all`: stops replicas, restarts postgres+mongo, starts replicas, restarts
  lb. Clock and gateway keep running (clock state and ports unchanged). Containers
  are restarted, not recreated.
* `start_replica` returns once the container started; call `wait_healthy`.
* `wait_healthy` requires every replica and the LB to answer `/healthz` 200 twice in
  a row, through the published ports.
* `rolling_deploy`: per replica, recreate with the new image, reload proxies, wait
  for that replica's `/healthz`; on timeout recreate every touched replica with its
  old image and return False.
* All mutating calls take a per-stack `flock` (`runs/<stack>/.lock`).

### Control API (theseus/control_api/)

Host process `python -m theseus.control_api --stack S --port P [--repo R]`,
127.0.0.1 only, started by `up(role="working")`, stopped by `down`. The repo is
`--repo`, else `$THESEUS_AGENT_REPO`, else `runs/<stack>/agent_repo.txt` (the
orchestrator writes it). Endpoints: `POST /deploy` (build + rolling deploy; 422 with
build log or rollback message), `GET /status`, `GET /logs?service=app-N|lb|postgres|mongo|build&tail=N`,
`POST /restart` (`{"replica": ...}` optional, one at a time), `POST /reset-data`.
One operation at a time (409 otherwise). Audit log:
`runs/<stack>/control_api_audit.jsonl` (every call, including 404s). Caller
input never selects a stack, image or Docker argument; no host ports or clock
admin address in any response.

## How things were verified (commands)

```
uv run pytest tests/env/test_clock.py -q          # 11 passed, no Docker
uv run theseus env up --stack envdev-a            # endpoints printed, ~32 s
uv run theseus env status --stack envdev-a        # 7 containers up, app-1/app-2/lb /healthz ok
curl $LB/whoami x4                                 # alternates app-1/app-2
curl -XPOST $CLOCK_ADMIN/admin/freeze -d '{"at":"2026-01-05T09:30:00.000Z"}'; curl $LB/now-proxy
                                                   # {"now": "2026-01-05T09:30:00.000Z", "epoch_ms": 1767605400000}
uv run theseus env down --stack envdev-a           # ~7 s
uv run pytest tests/env/test_stack.py -q -s        # 10 passed
uv run pytest tests/env/test_isolation.py -q       # 11 passed
uv run pytest tests/env/test_control_api.py -q     # 9 passed
uv run pytest tests/env/test_build.py -q           # 4 passed
```

`test_isolation.py::test_host_docker_internal_works_from_plain_bridge_control` is
the control experiment: from the default `bridge` network,
`host.docker.internal:<127.0.0.1-published port>` **does** reach the LB on this
Docker Desktop. From the app network the same targets (plus
`gateway.docker.internal`, 192.168.65.1-3/.254, both bridge gateways, the
gateway's pub IP) all fail.

## Blocked / not done

* Nothing hard-blocked.
* Package cache freezing for published runs (E6 "can be frozen") is not done.
* Build isolation relies on the deprecated classic builder (see Builds).
* Linux hosts: not tested. The control API forward relies on the gateway reaching
  the host's 127.0.0.1 via `host.docker.internal`, which works on Docker Desktop;
  on Linux the control API would have to bind the docker bridge address instead.
* The agent container itself (R3) isn't built here; it must join only
  `<run>-working_default` and get `PIP_INDEX_URL`, `PIP_TRUSTED_HOST=pkg-proxy`,
  `NPM_CONFIG_REGISTRY` in its env. The isolation tests use a probe container on that
  network as a stand-in.

## Proposed contract changes (not applied)

1. **`PIP_TRUSTED_HOST=pkg-proxy`** should be in `BUILD_ENV` (CONTRACTS.md section 3):
   pip ignores a plain-http index unless the host is trusted. `build_image` already
   passes it as an extra build arg.
2. Section 3 should say the app's Dockerfile must **declare `ARG PIP_INDEX_URL`,
   `ARG PIP_TRUSTED_HOST`, `ARG NPM_CONFIG_REGISTRY`** to see them (build args are
   not env vars unless declared), and that BuildKit-only Dockerfile syntax is not
   supported by restricted builds. INFRA.md for agents should say the same.
3. Section 4: `freeze` with an explicit `at` earlier than the current clock time is
   allowed (it's a deliberate set, like `reset`); "never goes backwards" holds for
   `freeze(null)`, `advance`, `resume` and running time. Without this the clock
   could never be frozen at a fixed date in the past (e.g. the `2026-01-05` example,
   or seeding 365 days of history).
4. Section 2: `clock` admin "never on the stack network" is implemented as
   "reachable on the stack network but refused with 403" (token injected by the
   gateway), which matches E2's "403 or no route". Also document the extra
   in-stack hosts `gateway` (aliases `gw-int`, `control-api` on working stacks).
5. Section 5: document that `restart_all` doesn't restart the clock (state would be
   lost), and that `start_replica` doesn't wait for health.

## Last full run

```
$ uv run pytest tests/env -q
45 passed, 1 warning in 210.66s (0:03:30)
```
test_stack.py was also run 3 times back to back after the drain/HTTP-hop fix: 3/3 green.
CLI deploy checked by hand: `theseus env deploy --stack envdev-a --repo docker/hello`
-> "deployed", rc 0; `--image envdev-hello:broken --health-timeout 8` -> "deploy FAILED,
rolled back", rc 1.

Cleanup after the session: all envdev-* stacks, the envdev-pkgproxy project, their
networks and volumes, and the envdev-*/theseus-* images were removed.

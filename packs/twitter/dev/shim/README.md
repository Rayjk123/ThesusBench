# TEMPORARY pytest shim (Twitter pack dev rig)

**Throwaway.** This stands in for the grader's real pytest plugin (`theseus.grader.plugin`)
until that is merged, so the content session can run the Twitter pack's hidden tests. Delete
`packs/twitter/dev/` once the real plugin and harness can grade the pack.

`conftest.py` is loaded as a plugin (`pytest -p conftest`, with this directory on
`PYTHONPATH`). It provides the fixtures from `theseus/grader/interfaces.py`:

| Fixture | Shim behaviour |
| --- | --- |
| `api`, `replica(name)` | httpx client; each response is checked against the stage's sliced OpenAPI (path, method, listed status or matching `expect_status`, JSON Schema of JSON bodies). Mismatches raise `ContractViolation`. |
| `raw_api` | plain httpx client at the LB |
| `clock` | clock stub admin API; reset before and after each test |
| `deployment` | `docker compose kill/start/restart` on the rig's project; refuses tests not marked `serial` |
| `eventually`, `ledger`, `payloads`, `unique` | as described in `interfaces.py`; `payloads` holds a small fixed list |

It also installs stand-ins for `theseus.grader.lib.iso`, `.leaks` and `codepoints`, but only
if the real modules are missing.

Rig-specific shortcuts the real plugin will not take:

- `needs_empty` truncates the reference schema's tables directly, then restarts both replicas.
  Only the rig knows the reference schema; the real harness restores a post-migration volume
  snapshot.
- Scheduling is done by `../run.sh`: `-m needs_empty` sequentially, then the rest with
  `-n 4`, then `-m "serial and not needs_empty"` sequentially.
- Test IDs (`NN.suite.name[param]`) are computed from the markers; `--theseus-ids=a,b*`
  selects by ID (`*` is the only wildcard) and stage `retires.yaml` files deselect retired IDs.
  `THESEUS_RESULTS` receives `{test_id: outcome}`.

Environment: `THESEUS_ENDPOINTS`, `THESEUS_STAGE`, `THESEUS_PACK`, `CDEV_PROJECT`,
`CDEV_COMPOSE_FILE`, `THESEUS_RESULTS`, `THESEUS_LEDGER`. `run.sh` sets all of them.

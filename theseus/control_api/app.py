"""E5: the control API, the agent's only handle on its working stack.

Runs on the host, bound to 127.0.0.1. The working stack's gateway exposes it on the
stack network as `control-api:7100`. Every endpoint acts on the one stack this
process was started for; nothing here takes a stack name, a host port, an image
name or a Docker argument from the caller, and nothing returns host ports or the
clock admin address.

| Call | Effect |
|---|---|
| `POST /deploy` | Build the agent's repo (Dockerfile at its root) and rolling-deploy it |
| `GET /status` | Replica health, deployed image, last deploy result |
| `GET /logs?service=app-1&tail=200` | Logs of app-N, lb, postgres, mongo, or `build` (last build) |
| `POST /restart` | Restart replicas one at a time (`{"replica": "app-1"}` for one) |
| `POST /reset-data` | Wipe Postgres and Mongo, restart replicas |

Every call is appended to runs/<stack>/control_api_audit.jsonl.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

LOG_SERVICES = ("lb", "postgres", "mongo")
MAX_TAIL = 2000


class ControlAPI:
    def __init__(self, stack: str, repo: Path | None, ops=None):
        from theseus.env import stack as ops_default

        self.stack = stack
        self.repo = Path(repo).resolve() if repo else None
        self.ops = ops or ops_default
        self.sd = self.ops.stack_dir(stack)
        self.busy = threading.Lock()
        self.last_deploy: dict | None = None
        self.deploy_count = 0

    # ------------------------------------------------------------ audit
    def audit(self, request: Request, status: int, t0: float, detail: dict | None = None) -> None:
        rec = {"ts": t0, "method": request.method, "path": request.url.path,
               "query": dict(request.query_params), "status": status,
               "ms": round((time.time() - t0) * 1000), "client": request.headers.get("x-real-ip") or (request.client.host if request.client else None)}
        if detail:
            rec["detail"] = detail
        self.sd.mkdir(parents=True, exist_ok=True)
        with open(self.sd / "control_api_audit.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")

    def replicas(self) -> list[str]:
        return self.ops.load_spec(self.stack).replica_names()

    # ------------------------------------------------------------ handlers
    def _exclusive(self, fn):
        if not self.busy.acquire(blocking=False):
            return 409, {"error": "another operation is in progress"}
        try:
            return fn()
        finally:
            self.busy.release()

    def repo_path(self) -> Path | None:
        """--repo, else $THESEUS_AGENT_REPO, else the path in runs/<stack>/agent_repo.txt."""
        import os

        if self.repo:
            return self.repo
        if os.environ.get("THESEUS_AGENT_REPO"):
            return Path(os.environ["THESEUS_AGENT_REPO"]).resolve()
        f = self.sd / "agent_repo.txt"
        if f.exists():
            return Path(f.read_text().strip()).resolve()
        return None

    def do_deploy(self) -> tuple[int, dict]:
        repo = self.repo_path()
        if repo is None:
            return 409, {"error": "no repo configured for this stack"}
        if not (repo / "Dockerfile").exists():
            return 409, {"error": "no Dockerfile at the repo root"}

        def run():
            self.deploy_count += 1
            n = self.deploy_count
            tag = f"theseus-work-{self.stack}:d{n}-{int(time.time())}"
            log = self.sd / "builds" / f"deploy-{n}.log"
            res = {"deploy": n, "started": time.time()}
            try:
                self.ops.build_image(repo, tag, 900, log_path=log)
            except Exception as e:  # noqa: BLE001
                res.update(ok=False, stage="build", error=_tail(str(e), 4000),
                           build_log=_tail(log.read_text() if log.exists() else "", 8000))
                self.last_deploy = res
                return 422, res
            (self.sd / "builds" / "last.log").write_text(log.read_text())
            ok = self.ops.rolling_deploy(self.stack, tag, 120)
            res.update(ok=ok, stage="deploy", finished=time.time())
            if not ok:
                res["error"] = "new image never became healthy (GET /healthz != 200); rolled back"
                res["logs_hint"] = "GET /logs?service=app-1"
            self.last_deploy = res
            return (200 if ok else 422), res

        return self._exclusive(run)

    def do_status(self) -> dict:
        spec = self.ops.load_spec(self.stack)
        reps = {r: {"healthy": self.ops._healthy(f"http://127.0.0.1:{spec.host_ports[r]}")}
                for r in spec.replica_names()}
        lb = self.ops._healthy(f"http://127.0.0.1:{spec.host_ports['lb']}")
        return {"replicas": reps, "lb_healthy": lb,
                "deploys": self.deploy_count, "last_deploy": self.last_deploy, "busy": self.busy.locked()}

    def do_logs(self, service: str, tail: int) -> tuple[int, str]:
        tail = max(1, min(int(tail), MAX_TAIL))
        if service == "build":
            p = self.sd / "builds" / "last.log"
            if self.last_deploy and self.last_deploy.get("stage") == "build":
                p = self.sd / "builds" / f"deploy-{self.last_deploy['deploy']}.log"
            if not p.exists():
                return 404, "no build yet\n"
            return 200, "\n".join(p.read_text().splitlines()[-tail:]) + "\n"
        if service not in (*self.replicas(), *LOG_SERVICES):
            return 400, f"service must be one of {', '.join([*self.replicas(), *LOG_SERVICES, 'build'])}\n"
        out = self.ops.logs(self.stack, service, tail)
        return 200, "\n".join(sorted(out.splitlines())[-tail:]) + "\n"

    def do_restart(self, replica: str | None) -> tuple[int, dict]:
        if replica is not None and replica not in self.replicas():
            return 400, {"error": f"replica must be one of {self.replicas()}"}

        def run():
            self.ops.restart_replicas(self.stack, [replica] if replica else None)
            return 200, {"ok": True, "restarted": [replica] if replica else self.replicas()}

        return self._exclusive(run)

    def do_reset(self) -> tuple[int, dict]:
        def run():
            self.ops.reset_data(self.stack)
            return 200, {"ok": True}

        return self._exclusive(run)


def _tail(s: str, n: int) -> str:
    return s if len(s) <= n else "..." + s[-n:]


async def _json_body(request: Request) -> dict:
    raw = await request.body()
    if not raw.strip():
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("body must be a JSON object")
    return data


def make_app(ctl: ControlAPI) -> Starlette:
    def wrap(handler):
        async def endpoint(request: Request):
            t0 = time.time()
            try:
                resp, detail = await handler(request)
            except (ValueError, json.JSONDecodeError) as e:
                resp, detail = JSONResponse({"error": str(e)}, status_code=400), None
            except Exception as e:  # noqa: BLE001
                resp, detail = JSONResponse({"error": f"internal error: {type(e).__name__}"}, 500), {"exc": str(e)[:2000]}
            ctl.audit(request, resp.status_code, t0, detail)
            return resp
        return endpoint

    async def deploy(request):
        code, body = await asyncio.to_thread(ctl.do_deploy)
        return JSONResponse(body, code), {"ok": body.get("ok"), "deploy": body.get("deploy")}

    async def status(request):
        return JSONResponse(await asyncio.to_thread(ctl.do_status)), None

    async def logs(request):
        code, text = await asyncio.to_thread(ctl.do_logs, request.query_params.get("service", "app-1"),
                                             int(request.query_params.get("tail", "200")))
        return PlainTextResponse(text, code), None

    async def restart(request):
        body = await _json_body(request)
        code, out = await asyncio.to_thread(ctl.do_restart, body.get("replica"))
        return JSONResponse(out, code), None

    async def reset(request):
        code, out = await asyncio.to_thread(ctl.do_reset)
        return JSONResponse(out, code), None

    async def healthz(request):
        return JSONResponse({"status": "ok"}), None

    async def not_found(request):
        return JSONResponse({"error": "not found"}, 404), None

    return Starlette(routes=[
        Route("/deploy", wrap(deploy), methods=["POST"]),
        Route("/status", wrap(status), methods=["GET"]),
        Route("/logs", wrap(logs), methods=["GET"]),
        Route("/restart", wrap(restart), methods=["POST"]),
        Route("/reset-data", wrap(reset), methods=["POST"]),
        Route("/healthz", wrap(healthz), methods=["GET"]),
        Route("/{path:path}", wrap(not_found), methods=["GET", "POST", "PUT", "PATCH", "DELETE"]),
    ])

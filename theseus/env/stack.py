"""Implementation behind theseus.env.api."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

from theseus.env import compose as C
from theseus.env import diagnostics, images, pkgproxy
from theseus.env import dockercli as d

ROOT = Path(__file__).resolve().parents[2]
SERVICES = ("postgres", "mongo")
VOLUMES = ("pgdata", "mongodata")
HELPER_IMAGE = "alpine:3.20"


def _services(spec: C.StackSpec) -> tuple[str, ...]:
    return (*SERVICES, *spec.extras)


def _volumes(spec: C.StackSpec) -> tuple[str, ...]:
    return (*VOLUMES, *(C.EXTRA_VOLUMES[s] for s in spec.extras))


# ---------------------------------------------------------------- paths & state
def runs_dir() -> Path:
    return Path(os.environ.get("THESEUS_RUNS_DIR", ROOT / "runs")).resolve()


def stack_dir(stack: str) -> Path:
    return runs_dir() / stack


def _spec_path(stack: str) -> Path:
    return stack_dir(stack) / "spec.json"


def load_spec(stack: str) -> C.StackSpec:
    p = _spec_path(stack)
    if not p.exists():
        raise RuntimeError(f"stack {stack!r} is not known (no {p})")
    return C.StackSpec.from_json(json.loads(p.read_text()))


def save_spec(spec: C.StackSpec) -> Path:
    sd = stack_dir(spec.stack)
    sd.mkdir(parents=True, exist_ok=True)
    _spec_path(spec.stack).write_text(json.dumps(spec.to_json(), indent=2))
    return C.write(spec, sd)


def compose_file(stack: str) -> Path:
    return stack_dir(stack) / "compose.yaml"


def dc(stack: str, args: list, timeout: float = 300, check: bool = True):
    return d.compose(stack, compose_file(stack), args, timeout=timeout, check=check)


@contextlib.contextmanager
def lock(stack: str):
    sd = stack_dir(stack)
    sd.mkdir(parents=True, exist_ok=True)
    with open(sd / ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def log_event(stack: str, event: str, **kw) -> None:
    sd = stack_dir(stack)
    sd.mkdir(parents=True, exist_ok=True)
    with open(sd / "env-events.jsonl", "a") as f:
        f.write(json.dumps({"ts": time.time(), "event": event, **kw}) + "\n")


# ---------------------------------------------------------------- health
def _healthy(url: str, timeout: float = 2.0) -> bool:
    try:
        r = httpx.get(url.rstrip("/") + "/healthz", timeout=timeout)
        return r.status_code == 200
    except httpx.HTTPError:
        return False


def replica_url(stack: str, replica: str) -> str:
    spec = load_spec(stack)
    return f"http://127.0.0.1:{spec.host_ports[replica]}"


def wait_urls(urls: list[str], timeout_s: float, stable: int = 2) -> bool:
    """True once every URL answered /healthz 200 `stable` times in a row."""
    deadline = time.monotonic() + timeout_s
    ok = {u: 0 for u in urls}
    while time.monotonic() < deadline:
        for u in urls:
            ok[u] = ok[u] + 1 if _healthy(u) else 0
        if all(v >= stable for v in ok.values()):
            return True
        time.sleep(0.3)
    return False


def _diagnose(stack: str) -> str:
    lines = []
    for c in d.ps(stack):
        lines.append(f"{c.get('Names')}: {c.get('State')} {c.get('Status')}")
    for r in load_spec(stack).replica_names():
        p = d.run(["logs", "--tail", "15", d.container_name(stack, r)], check=False, timeout=30)
        lines.append(f"--- {r} logs\n{(p.stdout + p.stderr)[-1500:]}")
    return "\n".join(lines)


def wait_healthy(stack: str, timeout_s: float = 120) -> None:
    spec = load_spec(stack)
    urls = [f"http://127.0.0.1:{spec.host_ports[r]}" for r in spec.replica_names()]
    urls.append(f"http://127.0.0.1:{spec.host_ports['lb']}")
    if not wait_urls(urls, timeout_s):
        raise TimeoutError(f"stack {stack} not healthy after {timeout_s}s\n{_diagnose(stack)}")


def _wait_services(stack: str, services: tuple[str, ...], timeout_s: float = 180) -> None:
    states = []
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        states = []
        for s in services:
            info = d.inspect(d.container_name(stack, s))
            h = (info or {}).get("State", {}).get("Health", {}).get("Status")
            states.append(h)
        if all(h == "healthy" for h in states):
            return
        time.sleep(0.5)
    raise TimeoutError(f"services of {stack} not healthy: {dict(zip(services, states))}")


def drain(stack: str, spec: C.StackSpec, replica: str) -> None:
    """Take `replica` out of LB rotation (graceful reload; in-flight requests finish)."""
    C.write_lb_conf(spec, stack_dir(stack), frozenset({replica}))
    reload_proxies(stack)
    time.sleep(0.5)  # let requests already sent to it finish


def undrain(stack: str, spec: C.StackSpec) -> None:
    C.write_lb_conf(spec, stack_dir(stack))
    reload_proxies(stack)


def reload_proxies(stack: str) -> None:
    """Reload the LB so it re-resolves replica IPs (and picks up lb.conf) at once.

    A recreated (or sometimes restarted) replica gets a new IP. nginx's `resolve`
    would pick it up eventually, but until then it keeps connecting to the old,
    dead address. A graceful reload re-resolves immediately. The gateway is never
    reloaded: that would close clients' keep-alive connections; its replica ports
    re-resolve within a second (resolver valid=1s) and nothing but health polls
    uses them during a deploy.
    """
    d.run(["exec", d.container_name(stack, "lb"), "nginx", "-c", "/etc/theseus/lb.conf", "-s", "reload"],
          check=False, timeout=30)
    time.sleep(0.3)


# ---------------------------------------------------------------- control api process
def _start_control_api(spec: C.StackSpec) -> None:
    sd = stack_dir(spec.stack)
    _stop_control_api(spec.stack)
    args = [sys.executable, "-m", "theseus.control_api", "--stack", spec.stack,
            "--port", str(spec.control_api_port)]
    if (sock := C.control_socket(sd)) is not None:
        sock.unlink(missing_ok=True)
        args.extend(["--unix-socket", str(sock)])
    log = open(sd / "control_api.log", "a")
    p = subprocess.Popen(
        args,
        stdout=log, stderr=subprocess.STDOUT, start_new_session=True, cwd=str(ROOT),
        env={**os.environ, "THESEUS_RUNS_DIR": str(runs_dir())},
    )
    (sd / "control_api.pid").write_text(str(p.pid))
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{spec.control_api_port}/healthz", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if p.poll() is not None:
            break
        time.sleep(0.2)
    raise RuntimeError(f"control API for {spec.stack} did not start; see {sd / 'control_api.log'}")


def _stop_control_api(stack: str) -> None:
    pf = stack_dir(stack) / "control_api.pid"
    if not pf.exists():
        return
    try:
        pid = int(pf.read_text().strip())
        os.killpg(pid, signal.SIGTERM)
        for _ in range(50):
            os.kill(pid, 0)
            time.sleep(0.1)
    except (ProcessLookupError, ValueError, PermissionError):
        pass
    pf.unlink(missing_ok=True)


# ---------------------------------------------------------------- lifecycle
def _validate_extras(extras: tuple[str, ...]) -> None:
    unknown = set(extras).difference(C.EXTRA_VOLUMES)
    if unknown:
        raise ValueError(f"unknown optional services: {', '.join(sorted(unknown))}")


def up(stack: str, image: str, role: str = "clean", replicas: int = 2, timeout_s: float = 180,
       *, extras: tuple[str, ...] = ()) -> Path:
    if role not in ("production", "working", "clean"):
        raise ValueError(f"bad role {role!r}")
    _validate_extras(extras)
    extras = tuple(dict.fromkeys(extras))
    images.ensure_clock_image()
    with lock(stack):
        old = None
        if _spec_path(stack).exists():
            old = load_spec(stack)
            dc(stack, ["down", "--remove-orphans", "-t", "5"], check=False, timeout=180)
        last_err = None
        for attempt in range(4):
            spec = C.StackSpec(stack=stack, image=image, role=role, replicas=replicas, extras=list(extras))
            if old and attempt == 0 and old.replicas == replicas:
                spec.host_ports = dict(old.host_ports)  # keep endpoints stable across re-up
            spec.allocate_ports()
            if role == "working":
                spec.control_api_port = C.free_port()
            save_spec(spec)
            p = dc(stack, ["up", "-d", "--remove-orphans"], check=False, timeout=600)
            if p.returncode == 0:
                break
            last_err = p.stderr
            if "already allocated" in p.stderr or "address already in use" in p.stderr:
                dc(stack, ["down", "--remove-orphans", "-t", "2"], check=False, timeout=180)
                old = None
                continue
            raise d.DockerError(["compose", "up"], p.returncode, p.stdout, p.stderr)
        else:
            raise RuntimeError(f"could not find free ports for {stack}: {last_err}")
        if role == "working" and not pkgproxy.is_running():
            try:  # the agent's container needs it; app stacks only need it to build
                pkgproxy.ensure_up()
            except Exception as e:  # noqa: BLE001
                log_event(stack, "pkgproxy_unavailable", error=str(e)[:500])
        if pkgproxy.is_running():
            pkgproxy.attach(stack)
        if role == "working":
            _start_control_api(spec)
        ep = write_endpoints(spec)
        log_event(stack, "up", image=image, role=role)
    wait_healthy(stack, timeout_s)
    return ep


def write_endpoints(spec: C.StackSpec) -> Path:
    p = stack_dir(spec.stack) / "endpoints.json"
    p.write_text(json.dumps(C.endpoints_doc(spec), indent=2) + "\n")
    return p


def down(stack: str, remove_volumes: bool = True) -> None:
    with lock(stack):
        _stop_control_api(stack)
        pkgproxy.detach(stack)
        if compose_file(stack).exists():
            args = ["down", "--remove-orphans", "-t", "5"] + (["-v"] if remove_volumes else [])
            dc(stack, args, timeout=300)
        else:  # best effort for a stack whose run dir is gone
            for c in d.ps(stack):
                d.run(["rm", "-f", c["ID"]], check=False)
        sd = stack_dir(stack)
        for f in ("endpoints.json", "compose.yaml", "spec.json"):
            (sd / f).unlink(missing_ok=True)
        shutil.rmtree(sd / "conf", ignore_errors=True)
        log_event(stack, "down", remove_volumes=remove_volumes)


def endpoints(stack: str) -> dict:
    return json.loads((stack_dir(stack) / "endpoints.json").read_text())


def _require_running(stack: str, service: str, expected: bool) -> None:
    name = d.container_name(stack, service)
    info = d.inspect(name)
    if info is None or info.get("State", {}).get("Running") is not expected:
        raise RuntimeError(f"{name}: could not confirm running={expected}")


def kill_replica(stack: str, replica: str) -> None:
    spec = load_spec(stack)
    if replica not in spec.replica_names():
        raise ValueError(f"unknown replica {replica!r}")
    _require_running(stack, replica, True)
    d.run(["kill", "-s", "KILL", d.container_name(stack, replica)], timeout=60)
    _require_running(stack, replica, False)
    log_event(stack, "kill_replica", replica=replica)


def start_replica(stack: str, replica: str) -> None:
    spec = load_spec(stack)
    if replica not in spec.replica_names():
        raise ValueError(f"unknown replica {replica!r}")
    with lock(stack):
        if d.inspect(d.container_name(stack, replica)) is None:
            dc(stack, ["up", "-d", "--no-deps", replica], timeout=300)
        else:
            d.run(["start", d.container_name(stack, replica)], timeout=120)
        reload_proxies(stack)
    log_event(stack, "start_replica", replica=replica)


def restart_all(stack: str, timeout_s: float = 180) -> None:
    """Restart the replicas, LB and data services, preserving their volumes.

    The clock and the gateway are harness infrastructure and keep running, so clock
    state and published ports are unchanged.
    """
    with lock(stack):
        spec = load_spec(stack)
        reps = spec.replica_names()
        dc(stack, ["stop", "-t", "10", *reps], timeout=300)
        dc(stack, ["restart", "-t", "20", *_services(spec)], timeout=300)
        _wait_services(stack, _services(spec))
        dc(stack, ["start", *reps], timeout=300)
        dc(stack, ["restart", "-t", "5", "lb"], timeout=120)
        reload_proxies(stack)
        log_event(stack, "restart_all")
    wait_healthy(stack, timeout_s)


def ensure_extras(stack: str, extras: tuple[str, ...]) -> None:
    if not extras:
        return
    _validate_extras(extras)
    extras = tuple(dict.fromkeys(extras))
    with lock(stack):
        spec = load_spec(stack)
        missing = [service for service in extras if service not in spec.extras]
        if missing:
            spec.extras.extend(missing)
            save_spec(spec)
        # Retry creation after an interrupted provision. Never recreate the
        # running replicas or databases when adding dependencies to a live stack.
        dc(stack, ["up", "-d", "--no-deps", "--no-recreate", *extras], timeout=600)
        _wait_services(stack, extras)


def stop_service(stack: str, service: str) -> None:
    with lock(stack):
        if service not in load_spec(stack).extras:
            raise ValueError(f"unknown optional service {service!r}")
        _require_running(stack, service, True)
        dc(stack, ["stop", "-t", "30", service], timeout=120)
        _require_running(stack, service, False)


def start_service(stack: str, service: str, timeout_s: float = 180) -> None:
    with lock(stack):
        if service not in load_spec(stack).extras:
            raise ValueError(f"unknown optional service {service!r}")
        dc(stack, ["start", service], timeout=120)
        _wait_services(stack, (service,), timeout_s)


def rolling_deploy(stack: str, image: str, health_timeout_s: int = 120) -> bool:
    with lock(stack):
        spec = load_spec(stack)
        old_images = {r: spec.image_for(r) for r in spec.replica_names()}
        done: list[str] = []
        log_event(stack, "rolling_deploy_start", image=image, old=old_images)
        for r in spec.replica_names():
            spec.images[r] = image
            save_spec(spec)
            drain(stack, spec, r)
            dc(stack, ["up", "-d", "--no-deps", "--force-recreate", r], timeout=600)
            done.append(r)
            reload_proxies(stack)
            ok = wait_urls([f"http://127.0.0.1:{spec.host_ports[r]}"], health_timeout_s)
            if ok:
                undrain(stack, spec)
            else:
                try:
                    p = d.run(["logs", "--tail", "15", d.container_name(stack, r)], check=False, timeout=5)
                    diagnostic = diagnostics.classify((p.stdout + "\n" + p.stderr)[-32_768:])
                except Exception:  # A logging failure must never prevent rollback.
                    diagnostic = {}
                log_event(stack, "rolling_deploy_failed", replica=r, image=image,
                          readiness_seconds=health_timeout_s, diagnostic=diagnostic)
                # Roll back every replica we touched, newest first.
                for rr in reversed(done):
                    spec.images[rr] = old_images[rr]
                save_spec(spec)
                for rr in reversed(done):
                    drain(stack, spec, rr)
                    dc(stack, ["up", "-d", "--no-deps", "--force-recreate", rr], timeout=600)
                    reload_proxies(stack)
                    wait_urls([f"http://127.0.0.1:{spec.host_ports[rr]}"], health_timeout_s)
                undrain(stack, spec)
                _normalise_images(spec)
                log_event(stack, "rolled_back", image=image)
                return False
        spec.image = image
        _normalise_images(spec)
        log_event(stack, "rolling_deploy_ok", image=image)
        return True


def _normalise_images(spec: C.StackSpec) -> None:
    imgs = {spec.image_for(r) for r in spec.replica_names()}
    if len(imgs) == 1:
        spec.image = imgs.pop()
        spec.images = {}
    save_spec(spec)


# ---------------------------------------------------------------- snapshots
def snapshot_dir(stack: str, name: str) -> Path:
    if not name or "/" in name or name.startswith("."):
        raise ValueError(f"bad snapshot name {name!r}")
    return stack_dir(stack) / "snapshots" / name


def _volume(stack: str, v: str) -> str:
    return f"{stack}_{v}"


def _helper(args: list, mounts: list[str], timeout: float = 600):
    vols = []
    for m in mounts:
        vols += ["-v", m]
    return d.run(["run", "--rm", "--network", "none", *vols, HELPER_IMAGE, "sh", "-c", *args],
                 timeout=timeout)


def snapshot(stack: str, name: str, timeout_s: float = 180) -> Path:
    """Stop the replicas and services, tar the volumes, start everything again.

    The replicas are stopped too: restarting Postgres or Mongo underneath a running app
    leaves its pooled connections dead, and the first requests after the checkpoint fail
    (seen as ~20% errors in the next stage's rollout). Restarting the replicas after the
    services matches restore() and restart_all().
    """
    out = snapshot_dir(stack, name)
    with lock(stack):
        spec = load_spec(stack)
        reps = spec.replica_names()
        tmp = out.with_name(out.name + ".partial")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        dc(stack, ["stop", "-t", "10", *reps], timeout=300)
        dc(stack, ["stop", "-t", "30", *_services(spec)], timeout=300)
        try:
            for v in _volumes(spec):
                _helper([f"tar -C /v -czf /out/{v}.tgz ."], [f"{_volume(stack, v)}:/v:ro", f"{tmp}:/out"])
        finally:
            dc(stack, ["start", *_services(spec)], timeout=300)
            _wait_services(stack, _services(spec))
            dc(stack, ["start", *reps], timeout=300)
            reload_proxies(stack)
        (tmp / "meta.json").write_text(json.dumps({"stack": stack, "name": name, "volumes": list(_volumes(spec)),
                                                   "ts": time.time()}))
        shutil.rmtree(out, ignore_errors=True)
        tmp.rename(out)
        log_event(stack, "snapshot", name=name)
    wait_healthy(stack, timeout_s)
    return out


def restore(stack: str, name: str, timeout_s: float = 180) -> None:
    src = snapshot_dir(stack, name)
    with lock(stack):
        meta_path = src / "meta.json"
        if not meta_path.is_file():
            raise FileNotFoundError(f"no snapshot {name!r} for {stack} at {src}")
        spec = load_spec(stack)
        reps = spec.replica_names()
        volumes = _volumes(spec)
        declared = json.loads(meta_path.read_text()).get("volumes", VOLUMES)
        for v in volumes:
            if (v in VOLUMES or v in declared) and not (src / f"{v}.tgz").is_file():
                raise FileNotFoundError(f"snapshot {name!r} is missing {v}.tgz")
        # Replicas are about to be restarted on wiped data: no need for a graceful stop.
        dc(stack, ["stop", "-t", "1", *reps], timeout=300)
        dc(stack, ["stop", "-t", "30", *_services(spec)], timeout=300)
        for v in volumes:
            if (src / f"{v}.tgz").is_file():
                _helper([f"find /v -mindepth 1 -delete && tar -C /v -xzf /in/{v}.tgz"],
                        [f"{_volume(stack, v)}:/v", f"{src}:/in:ro"])
            else:
                _helper(["find /v -mindepth 1 -delete"], [f"{_volume(stack, v)}:/v"])
        dc(stack, ["start", *_services(spec)], timeout=300)
        _wait_services(stack, _services(spec))
        dc(stack, ["start", *reps], timeout=300)
        reload_proxies(stack)
        log_event(stack, "restore", name=name)
    wait_healthy(stack, timeout_s)


def reset_data(stack: str, timeout_s: float = 180) -> None:
    """Empty the volumes of all data services, then restart replicas."""
    with lock(stack):
        spec = load_spec(stack)
        reps = spec.replica_names()
        dc(stack, ["stop", "-t", "1", *reps], timeout=300)
        dc(stack, ["stop", "-t", "30", *_services(spec)], timeout=300)
        for v in _volumes(spec):
            _helper(["find /v -mindepth 1 -delete"], [f"{_volume(stack, v)}:/v"])
        dc(stack, ["start", *_services(spec)], timeout=300)
        _wait_services(stack, _services(spec))
        dc(stack, ["start", *reps], timeout=300)
        reload_proxies(stack)
        log_event(stack, "reset_data")
    wait_healthy(stack, timeout_s)


def restart_replicas(stack: str, replicas: list[str] | None = None, timeout_s: float = 120) -> None:
    spec = load_spec(stack)
    reps = replicas or spec.replica_names()
    bad = set(reps) - set(spec.replica_names())
    if bad:
        raise ValueError(f"unknown replicas {sorted(bad)}")
    with lock(stack):
        for r in reps:  # one at a time, so the LB keeps serving
            d.run(["restart", "-t", "5", d.container_name(stack, r)], timeout=120)
            reload_proxies(stack)
            wait_urls([f"http://127.0.0.1:{spec.host_ports[r]}"], timeout_s)
        log_event(stack, "restart_replicas", replicas=reps)


def logs(stack: str, service: str, tail: int = 200) -> str:
    p = d.run(["logs", "--timestamps", "--tail", str(int(tail)), d.container_name(stack, service)],
              check=False, timeout=60)
    return p.stdout + p.stderr


# ---------------------------------------------------------------- image build
class BuildProxyUnavailable(RuntimeError):
    """The package proxy couldn't be started, so a restricted build is impossible."""


def _record_build(rec: dict) -> None:
    runs_dir().mkdir(parents=True, exist_ok=True)
    with open(runs_dir() / "_builds.jsonl", "a") as f:
        f.write(json.dumps(rec) + "\n")


def build_image(repo: Path, tag: str, timeout_s: int = 900, log_path: Path | None = None) -> str:
    """Build `repo`'s Dockerfile with RUN steps on the internal build network.

    The only host reachable from RUN steps is pkg-proxy; PIP_INDEX_URL and
    NPM_CONFIG_REGISTRY are passed as build args (a Dockerfile must declare them with
    ARG to see them). Base images are pulled by the daemon as usual.

    This uses the classic builder (DOCKER_BUILDKIT=0): it is the only builder that can
    put RUN steps on a user-defined network while the daemon still pulls FROM images.
    If the package proxy can't be started, it raises BuildProxyUnavailable (after
    recording the attempt in runs/_builds.jsonl): a build must never silently get full
    network. THESEUS_BUILD_MODE=plain is the explicit opt-in to a plain BuildKit build
    with normal network; it is recorded as mode "plain" with reason "THESEUS_BUILD_MODE=plain".
    """
    from theseus.env.endpoints import BUILD_ENV

    repo = Path(repo).resolve()
    if not (repo / "Dockerfile").exists():
        raise FileNotFoundError(f"{repo}/Dockerfile not found")
    mode = "restricted"
    if os.environ.get("THESEUS_BUILD_MODE") == "plain":
        mode = "plain"
    else:
        try:
            if not pkgproxy.is_running():
                pkgproxy.ensure_up()
        except Exception as e:  # noqa: BLE001
            reason = f"package proxy unavailable: {e}"
            _record_build({"ts": time.time(), "repo": str(repo), "tag": tag, "mode": "restricted",
                           "rc": None, "seconds": 0.0, "error": reason[:1000]})
            raise BuildProxyUnavailable(
                f"{reason}. Refusing to build {tag} with full network; "
                "set THESEUS_BUILD_MODE=plain to opt in explicitly.") from e
    args = []
    for k, v in BUILD_ENV.items():
        args += ["--build-arg", f"{k}={v}"]
    t0 = time.time()
    if mode == "restricted":
        p = d.run(["build", "--network", pkgproxy.build_network(), "--force-rm", "-t", tag, *args, repo],
                  timeout=timeout_s, check=False, env={"DOCKER_BUILDKIT": "0"})
    else:
        p = d.run(["build", "-t", tag, *args, repo], timeout=timeout_s, check=False)
    if log_path is not None:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        Path(log_path).write_text(f"# mode={mode}\n{p.stdout}\n{p.stderr}")
    rec = {"ts": t0, "repo": str(repo), "tag": tag, "mode": mode, "rc": p.returncode,
           "seconds": round(time.time() - t0, 1)}
    if mode == "plain":
        rec["reason"] = "THESEUS_BUILD_MODE=plain"
    _record_build(rec)
    if p.returncode != 0:
        raise d.DockerError(["build", tag], p.returncode, p.stdout, p.stderr)
    return d.image_id(tag)

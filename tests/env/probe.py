"""Run network probes from a throwaway container attached to a stack network."""
import json

from theseus.env import dockercli as d

PROBE_IMAGE = "python:3.12-slim"

_SCRIPT = r'''
import json, socket, sys, concurrent.futures as cf, urllib.request
targets = json.loads(sys.argv[1])
def tcp(t):
    h, p = t["host"], t["port"]
    try:
        s = socket.create_connection((h, p), timeout=t.get("timeout", 3))
        s.close()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "err": f"{type(e).__name__}: {e}"}
def http(t):
    try:
        req = urllib.request.Request(t["url"], method=t.get("method", "GET"),
                                     data=t.get("body", "").encode() or None,
                                     headers={"Content-Type": "application/json", **t.get("headers", {})})
        with urllib.request.urlopen(req, timeout=t.get("timeout", 5)) as r:
            return {"ok": True, "status": r.status, "body": r.read(2000).decode(errors="replace")}
    except urllib.error.HTTPError as e:
        return {"ok": True, "status": e.code, "body": e.read(2000).decode(errors="replace")}
    except Exception as e:
        return {"ok": False, "err": f"{type(e).__name__}: {e}"}
def one(t):
    return http(t) if "url" in t else tcp(t)
with cf.ThreadPoolExecutor(32) as ex:
    res = list(ex.map(one, targets))
print(json.dumps(res))
'''


def probe(network: str, targets: list[dict], extra_args: list[str] | None = None) -> list[dict]:
    """Each target is {"host", "port"} (TCP connect) or {"url", ...} (HTTP). Returns results in order."""
    p = d.run(["run", "--rm", "--network", network, *(extra_args or []), PROBE_IMAGE,
               "python", "-c", _SCRIPT, json.dumps(targets)], timeout=300)
    res = json.loads(p.stdout.strip().splitlines()[-1])
    for t, r in zip(targets, res):
        r["target"] = t
    return res


def shell(network: str, cmd: str, image: str = PROBE_IMAGE, timeout: float = 600):
    return d.run(["run", "--rm", "--network", network, image, "sh", "-c", cmd], timeout=timeout, check=False)

"""TEMPORARY dev-rig stand-in for the harness's persistence step (lifecycle step 8).

  persistence_check.py write <lb_url> <ledger.jsonl>   write ledger records through the API
  persistence_check.py check <lb_url> <ledger.jsonl> <stage_dir>
                                                        check every record against
                                                        <stage_dir>/persistence/expect.py
"""
import importlib.util
import json
import sys
from pathlib import Path

import httpx


def write(lb: str, ledger: Path, n: int = 60) -> None:
    c = httpx.Client(base_url=lb, timeout=10)
    recs = []
    for i in range(n):
        body = f"ledger m-{i:06d} café ☕ {'x' * (i % 7)}"
        m = c.post("/messages", json={"body": body}).raise_for_status().json()
        recs.append({"stage": 1, "kind": "message", "key": f"m-{i:06d}", "id": m["id"], "body": m["body"],
                     "created_at": m["created_at"], "edited": False, "deleted": False})
    for rec in recs[:10]:
        rec["body"] = rec["body"] + " (edited)"
        c.patch(f"/messages/{rec['id']}", json={"body": rec["body"]}).raise_for_status()
        rec["edited"] = True
    for rec in recs[10:20]:
        c.delete(f"/messages/{rec['id']}").raise_for_status()
        rec["deleted"] = True
    with ledger.open("w") as f:
        for rec in recs:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"wrote {len(recs)} ledger records")


def check(lb: str, ledger: Path, stage_dir: Path) -> int:
    spec = importlib.util.spec_from_file_location("expect_mod", stage_dir / "persistence" / "expect.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    c = httpx.Client(base_url=lb, timeout=10)
    bad = 0
    recs = [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()]
    for rec in recs:
        e = mod.expect(rec)
        r = c.request(e.method, e.path)
        ok = r.status_code == e.status
        if ok and e.body_subset:
            body = r.json()
            ok = all(body.get(k) == v for k, v in e.body_subset.items())
        if ok and e.headers_subset:
            ok = all(r.headers.get(k) == v for k, v in e.headers_subset.items())
        if not ok:
            bad += 1
            print(f"MISMATCH {rec['key']}: expected {e}, got {r.status_code} {r.text[:200]}")
    print(f"{stage_dir.name}: {len(recs) - bad}/{len(recs)} ledger records match")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1] == "write":
        write(sys.argv[2], Path(sys.argv[3]))
    else:
        sys.exit(check(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])))

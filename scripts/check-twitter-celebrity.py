"""Check Stage 18 delivery against a restored, full-scale checkpoint."""
from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

import httpx

from theseus.data.delivery import ProbeError, probe
from theseus.env import api as env
from theseus.env import dockercli
from theseus.env.stack import snapshot_dir

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--stack", required=True, help="Fresh throwaway stack name")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", args.stack):
        parser.error("invalid stack name")
    checkpoint = args.checkpoint
    destination = snapshot_dir(args.stack, "celebrity-probe")
    if destination.parent.parent.exists():
        parser.error("choose a fresh stack name")

    try:
        meta = json.loads((checkpoint / "checkpoint.json").read_text())
        if meta.get("stage") != 18 or meta.get("seeded") is not True:
            raise ProbeError("a seeded Stage 18 checkpoint is required")
        if dockercli.ps(args.stack):
            raise ProbeError("choose a stack name without existing Docker containers")
        try:
            env.up(args.stack, meta["image"], "production")
            shutil.copytree(checkpoint, destination, ignore=shutil.ignore_patterns(
                "ledger.jsonl", "checkpoint.json", "seed_state.json",
            ))
            env.restore(args.stack, "celebrity-probe")
            with httpx.Client(base_url=env.endpoints(args.stack)["lb"], timeout=10) as client:
                report = probe(client)
            report["checkpoint"] = {"stage": meta["stage"], "run": meta.get("run"), "image": meta["image"]}
        finally:
            env.down(args.stack)
    except (httpx.HTTPError, OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        print(json.dumps({"passed": None, "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

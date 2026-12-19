"""Run two unofficial, local file-generation pilots sequentially."""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from theseus.agents.ollama import inspect_model
from theseus.env.stack import runs_dir

MODELS = {"qwen": "qwen3-coder:30b", "dev": "devstral:24b"}
SUBMIT = Path(__file__).with_name("ollama-submit.py")


def pilot(name, model, seed, prefix, stages):
    rid = f"{prefix}-{name}-{seed}"
    root = runs_dir() / rid
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", rid):
        raise ValueError("Invalid pilot ID")
    if root.exists():
        raise ValueError(f"Run already exists: {rid}")
    cmd = [str(Path(sys.executable).with_name("theseus")), "run", "twitter", "--agent", "external",
           "--model", model, "--stages", stages, "--seed", str(seed), "--run-id", rid,
           "--minutes", "8", "--retries", "2", "--usd", "0"]
    proc = subprocess.Popen(cmd)
    try:
        while proc.poll() is None:
            for ticket in sorted(root.glob("stages/[0-9][0-9]/agent/EXTERNAL.md")):
                agent = ticket.parent
                if (agent / "DONE").exists() or not ticket.is_file():
                    continue
                active = json.loads((root / "run.json").read_text()).get("active_attempt")
                if not active or active["stage"] != int(agent.parent.name):
                    continue
                # Stop the helper before the harness can archive a timed-out attempt.
                remaining = active["budget"]["wall_seconds"] - (time.time() - ticket.stat().st_mtime)
                if remaining <= 3:
                    raise TimeoutError("No generation time left")
                subprocess.run([sys.executable, str(SUBMIT), str(root), str(active["stage"]), model],
                               check=True, timeout=remaining - 2)
            time.sleep(1)
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait()
    meta = json.loads((root / "run.json").read_text())
    if proc.returncode not in (0, 1) or not meta["finished"] or not meta["verdicts"]:
        raise RuntimeError(f"Incomplete pilot {rid}")
    for rows in meta["attempts"].values():
        for row in rows:
            if row["usage"]["tokens"] is None:
                raise ValueError("Missing local generation counts")
    return meta["verdicts"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--stages", choices=["1", "1-5"], default="1")
    args = parser.parse_args()
    for model in MODELS.values():
        inspect_model(model)
    order = list(MODELS) if args.seed % 2 else list(reversed(MODELS))
    failed = False
    for name in order:
        try:
            print(name, pilot(name, MODELS[name], args.seed, args.prefix, args.stages), flush=True)
        except (subprocess.SubprocessError, ValueError, OSError, RuntimeError) as exc:
            print(name, "incomplete", type(exc).__name__, flush=True)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())

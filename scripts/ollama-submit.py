"""Submit files from a local model to a waiting, unofficial external trial."""
import argparse
import json
import os
import re
import subprocess
from pathlib import Path

import httpx

from theseus.agents.ollama import inspect_model

SCHEMA = {
    "type": "object",
    "required": ["files"],
    "additionalProperties": False,
    "properties": {"files": {"type": "array", "minItems": 1, "maxItems": 30, "items": {
        "type": "object", "required": ["path", "content"], "additionalProperties": False,
        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
    }}},
}
INPUTS = {"TICKET.md", "openapi.yaml", "INFRA.md"}
CODE_SUFFIXES = {".py", ".js", ".mjs", ".cjs", ".ts", ".json", ".txt", ".sql", ".toml"}
PINNED = {"qwen3-coder:30b", "devstral:24b"}


def writable_name(name):
    return (isinstance(name, str) and name not in INPUTS
            and all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,100}", p) for p in name.split("/"))
            and (name == "Dockerfile" or Path(name).suffix in CODE_SUFFIXES))


def candidate_files(repo):
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=repo).decode().split("\0")
    return {name: (repo / name).read_text() for name in names
            if (name in INPUTS or writable_name(name))
            and (repo / name).is_file() and not (repo / name).is_symlink()}


def validate_files(repo, response):
    files = response["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= 30:
        raise ValueError("Expected 1 to 30 files")
    paths = {}
    for entry in files:
        name, content = entry["path"], entry["content"]
        if not writable_name(name) or not isinstance(content, str) or len(content) > 120_000:
            raise ValueError("Invalid submission file path or contents")
        target = repo / name
        if target in paths or any(p.is_symlink() for p in (target, *target.parents)):
            raise ValueError("Duplicate path or symlink")
        paths[target] = content
    if any(parent in paths for path in paths for parent in path.parents):
        raise ValueError("A file path is also a parent directory")
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("stage", type=int)
    parser.add_argument("model", choices=sorted(PINNED))
    args = parser.parse_args()
    repo = (args.run / "repo").resolve()
    agent = args.run / "stages" / f"{args.stage:02d}" / "agent"
    if json.loads((args.run / "run.json").read_text()).get("agent") != "external":
        raise ValueError("Expected an external-agent trial")
    if not (agent / "EXTERNAL.md").exists() or (agent / "DONE").exists():
        raise ValueError("The external stage is not waiting for a submission")
    manifest = inspect_model(args.model)
    prompt = (
        "Implement the current ticket in this backend. The attached files show the existing candidate "
        "and deployment contract. Preserve working behavior and production data. Return one JSON "
        "object with a files array of {path, content} entries for new or changed files only. "
        "Each path is relative and each content is the entire file. Include a Dockerfile at the root "
        "if needed. Paths may only contain ordinary source and manifest files. Work without tools.\n\n"
        + json.dumps(candidate_files(repo), ensure_ascii=False)
    )
    with httpx.Client(base_url="http://127.0.0.1:11434", trust_env=False, timeout=httpx.Timeout(420, connect=5)) as client:
        result = client.post("/api/generate", json={
            "model": args.model, "prompt": prompt, "stream": False, "format": SCHEMA,
            "options": {"temperature": 0, "seed": 0, "num_ctx": 32768, "num_predict": 8000},
        }).raise_for_status().json()
    (agent / "ollama-response.json").write_text(json.dumps({"model_manifest": manifest, "response": result}, indent=2))
    if result.get("model") != args.model or result.get("done_reason") != "stop":
        raise ValueError("Local generation was incomplete or used a different model")
    paths = validate_files(repo, json.loads(result["response"]))
    for target, content in paths.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    pending = agent / ".submission-finished"
    pending.touch()
    os.replace(pending, agent / "DONE")


if __name__ == "__main__":
    main()

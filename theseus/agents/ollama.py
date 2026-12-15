"""Unofficial, metered local model access over Docker Desktop's host gateway."""
from __future__ import annotations

import re

import httpx

UPSTREAM = "http://host.docker.internal:11434"


def inspect_model(model: str) -> dict[str, str]:
    """Record the installed local digest, rejecting models that dispatch to Ollama Cloud."""
    if "cloud" in model.lower().split(":")[-1].split("-"):
        raise ValueError("Choose a locally installed Ollama model.")
    try:
        with httpx.Client(base_url="http://127.0.0.1:11434", trust_env=False, timeout=5) as client:
            listed = client.get("/api/tags").raise_for_status().json()
            version = client.get("/api/version").raise_for_status().json()["version"]
    except (httpx.HTTPError, ValueError, KeyError):
        raise ValueError("Could not inspect the local Ollama service on 127.0.0.1:11434.") from None
    for row in listed["models"]:
        if model not in (row.get("name"), row.get("model")):
            continue
        digest = row.get("digest", "").removeprefix("sha256:")
        if not row.get("remote_model") and not row.get("remote_host") and re.fullmatch(r"[a-f0-9]{64}", digest):
            return {"model": model, "digest": digest, "ollama_version": version}
    raise ValueError("Use the full tag of an installed Ollama model with a local digest.")

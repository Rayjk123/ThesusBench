"""OpenAPI slicing by ``x-theseus-since`` and ``x-theseus-until`` (CONTRACTS.md section 6).

Stage N's ``openapi.yaml`` is cumulative. The slice removes every path, operation,
parameter or schema property (in fact: any mapping value or list element) whose
``x-theseus-since`` is greater than N, or whose ``x-theseus-until`` (the last stage it
exists in, for things a later stage retires) is less than N, then removes every
``x-theseus-*`` key.

Details that the contract leaves open, decided here:

* A removed schema property is also dropped from that schema's ``required`` list.
* A path item left with no operations is removed.
* ``x-theseus-since`` and ``x-theseus-until`` may be ints or numeric strings.
"""
from __future__ import annotations

import copy
from typing import Any

SINCE = "x-theseus-since"
UNTIL = "x-theseus-until"
PREFIX = "x-theseus-"
VARIANTS = "x-theseus-schema-variants"
HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}


class SliceError(ValueError):
    pass


def _mark(node: Any, key: str) -> int | None:
    if isinstance(node, dict) and key in node:
        v = node[key]
        try:
            return int(v)
        except (TypeError, ValueError):
            raise SliceError(f"{key} must be an integer, got {v!r}") from None
    return None


def _gone(node: Any, stage: int) -> bool:
    """True when ``node`` doesn't exist at ``stage``: not added yet, or already retired."""
    if isinstance(node, dict) and any(not _gone(variant, stage) for variant in node.get(VARIANTS, [])):
        return False
    since, until = _mark(node, SINCE), _mark(node, UNTIL)
    return (since is not None and since > stage) or (until is not None and until < stage)


def _prune(node: Any, stage: int) -> Any:
    if isinstance(node, dict):
        if variants := node.get(VARIANTS):
            matches = [variant for variant in variants if not _gone(variant, stage)]
            if len(matches) > 1:
                raise SliceError(f"{VARIANTS} has overlapping variants at stage {stage}")
            if matches:
                return _prune(matches[0], stage)
        out: dict[str, Any] = {}
        removed_props: list[str] = []
        for key, value in node.items():
            if _gone(value, stage):
                if key == "properties":
                    # the whole properties block is gated: treat each as removed
                    removed_props.extend(value.keys() if isinstance(value, dict) else [])
                continue
            if key == "properties" and isinstance(value, dict):
                props: dict[str, Any] = {}
                for pname, pval in value.items():
                    if _gone(pval, stage):
                        removed_props.append(pname)
                        continue
                    props[pname] = _prune(pval, stage)
                out[key] = props
                continue
            out[key] = _prune(value, stage)
            # Future parameters and headers must not change earlier operation contracts.
            if key in ("parameters", "headers") and value and out[key] in ([], {}):
                del out[key]
        if removed_props and isinstance(out.get("required"), list):
            out["required"] = [r for r in out["required"] if r not in removed_props]
            if not out["required"]:
                del out["required"]
        return out
    if isinstance(node, list):
        res = []
        for item in node:
            if _gone(item, stage):
                continue
            res.append(_prune(item, stage))
        return res
    return node


def _strip(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip(v) for k, v in node.items() if not (isinstance(k, str) and k.startswith(PREFIX))}
    if isinstance(node, list):
        return [_strip(v) for v in node]
    return node


def slice_openapi(doc: dict[str, Any], stage: int) -> dict[str, Any]:
    """Return a new document: stage-``stage`` view of ``doc`` with x-theseus-* removed."""
    doc = _prune(copy.deepcopy(doc), stage)
    paths = doc.get("paths")
    if isinstance(paths, dict):
        for p in list(paths):
            item = paths[p]
            if isinstance(item, dict) and not (HTTP_METHODS & set(item)) and "$ref" not in item:
                del paths[p]
    return _strip(doc)


def dangling_refs(doc: dict[str, Any]) -> list[str]:
    """Local ``$ref``s (``#/...``) that don't resolve, e.g. after slicing removed their target."""
    bad: list[str] = []

    def resolve(ref: str) -> bool:
        node: Any = doc
        for part in ref[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                return False
        return True

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/") and not resolve(ref):
                bad.append(ref)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(doc)
    return sorted(set(bad))


def close_objects(doc: dict[str, Any]) -> dict[str, Any]:
    """Copy of ``doc`` where object schemas with ``properties`` and no explicit
    ``additionalProperties`` get ``additionalProperties: false``.

    Used by the grader's ``api`` fixture so an undocumented response field is a
    contract violation. Schemas that are direct members of ``allOf`` are left open,
    because closing them would reject the other members' properties.
    """
    doc = copy.deepcopy(doc)

    def walk(node: Any, in_allof: bool = False) -> None:
        if isinstance(node, dict):
            if (
                not in_allof
                and isinstance(node.get("properties"), dict)
                and "additionalProperties" not in node
                and node.get("type", "object") == "object"
                and "allOf" not in node
            ):
                node["additionalProperties"] = False
            for k, v in node.items():
                if k == "allOf" and isinstance(v, list):
                    for m in v:
                        walk(m, in_allof=True)
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(doc)
    return doc

"""load.yaml parsing (build spec, "Load and chaos")."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

_DUR = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h)?\s*$")
_UNIT = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, None: 1}
# walk (load the next page with a cursor) and user_list (one user's messages) are ops a stage's
# own script defines in `custom`; the shared library doesn't implement them (stage 5 on).
OPS = ("get", "post", "patch", "delete", "list", "login", "walk", "user_list",
       "profile", "follow_list", "follow", "unfollow", "feed", "explore",
       "like", "unlike", "like_count", "bookmark", "unbookmark", "bookmarks", "reply", "thread", "search", "chronological", "block", "unblock", "celebrity_post",
       "notifications", "community_post", "community_reply", "community_explore", "community_feed",
       "community_notifications", "private_member", "private_outsider", "hidden_message", "report_review")
ACTIONS = ("kill_replica",)


class LoadSpecError(ValueError):
    pass


def parse_duration(v) -> float:
    """'120s', '2m', '500ms', 15 -> seconds."""
    if isinstance(v, (int, float)):
        return float(v)
    m = _DUR.match(str(v))
    if not m:
        raise LoadSpecError(f"bad duration {v!r}")
    return float(m.group(1)) * _UNIT[m.group(2)]


@dataclass
class ChaosAction:
    at_s: float
    action: str
    target: str
    restore_after_s: float


@dataclass
class LoadSpec:
    dir: Path
    script: str
    rate: float
    duration_s: float
    warmup_s: float
    mix: dict[str, float]
    pool: int = 500
    p95_ms: float | None = None
    p95_of: list[str] | None = None        # request names the p95 threshold covers (None: all)
    p95_by_name: dict[str, float] = field(default_factory=dict)   # own p95 limit per request name
    tokens: int = 0                        # signed-in users k6 setup() makes (auth stages)
    walk_pages: int = 0                    # walk: {max_pages, limit}: how deep cursor walks go
    walk_limit: int = 0                    # (k6 env WALK_PAGES / WALK_LIMIT; Traffic section)
    error_rate: float | None = None
    chaos: list[ChaosAction] = field(default_factory=list)
    chaos_error_rate: float | None = None
    lost_writes: bool = True

    @property
    def script_path(self) -> Path:
        return self.dir / self.script


def load_spec(path: Path) -> LoadSpec:
    raw = yaml.safe_load(path.read_text()) or {}
    for k in ("script", "rate", "duration"):
        if k not in raw:
            raise LoadSpecError(f"{path}: missing {k!r}")
    mix = {str(k): float(v) for k, v in (raw.get("mix") or {"get": 1}).items()}
    unknown = set(mix) - set(OPS)
    if unknown:
        raise LoadSpecError(f"{path}: unknown ops in mix: {sorted(unknown)}")
    thr = raw.get("thresholds") or {}
    chaos_raw = raw.get("chaos") or []
    during = raw.get("thresholds_during_chaos")
    if isinstance(chaos_raw, dict):   # {actions: [...], thresholds_during_chaos: {...}}
        during = during or chaos_raw.get("thresholds_during_chaos")
        chaos_raw = chaos_raw.get("actions") or []
    actions = []
    for item in chaos_raw:
        if "thresholds_during_chaos" in item:     # the build spec's inline form
            during = during or item["thresholds_during_chaos"]
            if "action" not in item:
                continue
        if item.get("action") not in ACTIONS:
            raise LoadSpecError(f"{path}: unknown chaos action {item.get('action')!r}")
        actions.append(ChaosAction(at_s=parse_duration(item["at"]), action=item["action"],
                                   target=str(item["target"]),
                                   restore_after_s=parse_duration(item.get("restore_after", "20s"))))
    spec = LoadSpec(
        dir=path.parent, script=str(raw["script"]), rate=float(raw["rate"]),
        duration_s=parse_duration(raw["duration"]), warmup_s=parse_duration(raw.get("warmup", 0)),
        mix=mix, pool=int(raw.get("pool", 500)),
        p95_ms=thr.get("p95_ms"), p95_of=thr.get("p95_of"), error_rate=thr.get("error_rate"),
        p95_by_name={str(k): float(v) for k, v in (thr.get("p95_by_name") or {}).items()},
        tokens=int(raw.get("tokens", 0)),
        walk_pages=int((raw.get("walk") or {}).get("max_pages", 0)),
        walk_limit=int((raw.get("walk") or {}).get("limit", 20)) if raw.get("walk") else 0,
        chaos=sorted(actions, key=lambda a: a.at_s),
        chaos_error_rate=(during or {}).get("error_rate"),
        lost_writes=str(raw.get("lost_writes", "check")) == "check",
    )
    if "login" in mix and spec.tokens < 1:
        raise LoadSpecError(f"{path}: the login op needs tokens >= 1 (users to log in as)")
    if "walk" in mix and spec.walk_pages < 1:
        raise LoadSpecError(f"{path}: the walk op needs walk: {{max_pages: N, limit: L}}")
    if spec.walk_pages and not 1 <= spec.walk_limit <= 100:
        raise LoadSpecError(f"{path}: walk.limit must be 1-100")
    if spec.p95_of and spec.p95_by_name and set(spec.p95_of) & set(spec.p95_by_name):
        raise LoadSpecError(f"{path}: a request name is in both p95_of and p95_by_name")
    if not spec.script_path.is_file():
        raise LoadSpecError(f"{path}: script {spec.script} not found")
    return spec


def find_spec(stage_dir: Path) -> LoadSpec | None:
    p = Path(stage_dir) / "load" / "load.yaml"
    return load_spec(p) if p.is_file() else None

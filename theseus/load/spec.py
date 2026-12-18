"""load.yaml parsing (build spec, "Load and chaos")."""
from __future__ import annotations

import re
from math import isfinite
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
       "community_notifications", "private_member", "private_outsider", "hidden_message", "report_review",
       "schedule_status", "delegated_read", "revoked_read", "export_download", "foreign_export",
       "old_link", "legacy_client")
ACTIONS = ("kill_replica", "stop_service")
CHAOS_SERVICES = ("redis", "rabbitmq")
REDIS_OUTAGE_GRACE_S = 1.0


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
    redis_fail_closed: bool = False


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
    chaos_recovery_s: float | None = None

    stretch: bool = False
    paired_feeds: bool = False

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
        action = ChaosAction(at_s=parse_duration(item["at"]), action=item["action"],
                             target=str(item["target"]),
                             restore_after_s=parse_duration(item.get("restore_after", "20s")),
                             redis_fail_closed=item.get("redis_fail_closed", False))
        if action.action == "stop_service" and action.target not in CHAOS_SERVICES:
            raise LoadSpecError(f"{path}: unsupported chaos service {action.target!r}")
        if not all(isfinite(v) and v >= 0 for v in (action.at_s, action.restore_after_s)):
            raise LoadSpecError(f"{path}: chaos offsets must be nonnegative and finite")
        if not isinstance(action.redis_fail_closed, bool):
            raise LoadSpecError(f"{path}: redis_fail_closed must be a boolean")
        if action.redis_fail_closed and (action.action != "stop_service" or action.target != "redis"
                                         or action.restore_after_s <= REDIS_OUTAGE_GRACE_S * 2):
            raise LoadSpecError(f"{path}: redis_fail_closed needs stop_service on redis for more than 2s")
        actions.append(action)
    recovery = (during or {}).get("recovery_s")
    if recovery is not None:
        recovery = parse_duration(recovery)
        if not actions or not isfinite(recovery) or recovery < 0:
            raise LoadSpecError(f"{path}: recovery_s needs a chaos action and a nonnegative, finite limit")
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
        paired_feeds=raw.get("paired_feeds") is True,
        chaos_recovery_s=recovery, stretch=raw.get("stretch") == "v1",
    )
    if spec.paired_feeds and not {"feed", "celebrity_post"} <= spec.p95_by_name.keys():
        raise LoadSpecError(f"{path}: paired feeds need latency targets for feed and celebrity_post")
    if "stretch" in raw and (not spec.stretch or not spec.p95_ms or spec.error_rate is None):
        raise LoadSpecError(f"{path}: stretch requires v1 and p95_ms and error_rate thresholds")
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

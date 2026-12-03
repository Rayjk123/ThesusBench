"""Load and validate a pack directory (CONTRACTS.md section 6)."""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import jinja2
import jsonschema
import yaml

from theseus.packloader.openapi import SliceError, dangling_refs, slice_openapi
from theseus.packloader.retires import glob_match

REPO_ROOT = Path(__file__).resolve().parents[2]
PACK_SCHEMA = REPO_ROOT / "schemas" / "pack.schema.json"
TEST_ID_RE = re.compile(r"^\d{2}\.(feature|retirement|persistence|security)\..+")
SUITE_DIRS = ("feature", "security", "retirement", "persistence")


class PackError(Exception):
    """The pack (or one of its files) is malformed."""


def _read_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise PackError(f"{path}: invalid YAML: {e}") from e


@dataclass(frozen=True)
class Retires:
    stage: int
    globs: tuple[str, ...]
    reason: str

    def matches(self, test_id: str) -> bool:
        return any(glob_match(g, test_id) for g in self.globs)


CAUGHT_BY = ("load", "rollout")


@dataclass(frozen=True)
class Mutant:
    name: str
    base: str
    expect_failing: tuple[str, ...]
    patch: Path
    caught_by: str | None = None  # "load" | "rollout": caught outside pytest

    @property
    def base_dir(self) -> Path:
        return self.patch.parents[1] / "reference" / self.base


@dataclass
class Stage:
    number: int
    slug: str
    title: str
    dir: Path
    contradiction: dict[str, Any] | None = None
    services: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return f"{self.number:02d}-{self.slug}"

    @property
    def tests_dir(self) -> Path:
        return self.dir / "tests"

    @property
    def ticket_template(self) -> Path:
        return self.dir / "ticket.md.tmpl"

    @property
    def openapi_path(self) -> Path:
        return self.dir / "openapi.yaml"

    @property
    def expect_path(self) -> Path:
        return self.dir / "persistence" / "expect.py"

    def suite_dirs(self) -> dict[str, Path]:
        return {s: self.tests_dir / s for s in SUITE_DIRS if (self.tests_dir / s).is_dir()}

    @cached_property
    def retires(self) -> Retires | None:
        p = self.dir / "retires.yaml"
        if not p.exists():
            return None
        data = _read_yaml(p) or {}
        if not isinstance(data, dict) or not isinstance(data.get("retires"), list):
            raise PackError(f"{p}: expected a mapping with a 'retires' list")
        globs = data["retires"]
        if not all(isinstance(g, str) and g for g in globs):
            raise PackError(f"{p}: every retires entry must be a non-empty string")
        reason = data.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise PackError(f"{p}: 'reason' (a non-empty string) is required")
        extra = set(data) - {"retires", "reason"}
        if extra:
            raise PackError(f"{p}: unknown keys {sorted(extra)}")
        return Retires(self.number, tuple(globs), reason)


class Pack:
    def __init__(self, root: Path, meta: dict[str, Any]):
        self.root = root
        self.meta = meta
        self.id: str = meta["id"]
        self.name: str = meta["name"]
        self.version: str = meta["version"]
        self.ticket_vars: dict[str, Any] = dict(meta.get("ticket_vars") or {})
        # First stage whose writes need a signed-in user (None: the pack has no accounts).
        self.auth_from: int | None = meta.get("auth_from")
        self.stages: list[Stage] = []
        for s in meta["stages"]:
            d = root / "stages" / f"{s['number']:02d}-{s['slug']}"
            self.stages.append(
                Stage(
                    number=s["number"],
                    slug=s["slug"],
                    title=s["title"],
                    dir=d,
                    contradiction=s.get("contradiction"),
                    services=list(s.get("services") or []),
                )
            )
        nums = [s.number for s in self.stages]
        if len(set(nums)) != len(nums):
            raise PackError(f"{root}/pack.yaml: duplicate stage numbers")
        if nums != sorted(nums):
            raise PackError(f"{root}/pack.yaml: stages must be listed in increasing order")
        self._openapi_cache: dict[int, dict[str, Any]] = {}

    def __repr__(self) -> str:
        return f"Pack({self.id!r}, stages={[s.number for s in self.stages]})"

    # -- stages ---------------------------------------------------------------
    def stage(self, n: int) -> Stage:
        for s in self.stages:
            if s.number == n:
                return s
        raise PackError(f"pack {self.id!r} has no stage {n}")

    def auth_on(self, n: int) -> bool:
        """True when stage n's API needs a signed-in user for writes (``auth_from`` <= n)."""
        return self.auth_from is not None and n >= self.auth_from

    def stages_upto(self, n: int) -> list[Stage]:
        return [s for s in self.stages if s.number <= n]

    def stage_for_path(self, path: Path) -> Stage | None:
        path = Path(path).resolve()
        for s in self.stages:
            try:
                path.relative_to(s.dir.resolve())
                return s
            except ValueError:
                continue
        return None

    # -- tickets --------------------------------------------------------------
    def render_ticket(self, n: int, **overrides: Any) -> str:
        st = self.stage(n)
        if not st.ticket_template.exists():
            raise PackError(f"{st.ticket_template}: missing")
        env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(str(st.dir)),
            undefined=jinja2.StrictUndefined,
            keep_trailing_newline=True,
            autoescape=False,
        )
        ctx: dict[str, Any] = {
            **self.ticket_vars,
            "stage": {"number": st.number, "slug": st.slug, "title": st.title},
            "pack": {"id": self.id, "name": self.name, "version": self.version},
        }
        ctx.update(overrides)
        try:
            text = env.get_template("ticket.md.tmpl").render(**ctx)
        except jinja2.TemplateError as e:
            raise PackError(f"{st.ticket_template}: {e}") from e
        from theseus.packloader.traffic import traffic_section
        traffic = traffic_section(st.dir)
        return text.rstrip() + "\n\n" + traffic if traffic else text

    # -- OpenAPI --------------------------------------------------------------
    def raw_openapi(self, n: int) -> dict[str, Any]:
        p = self.stage(n).openapi_path
        if not p.exists():
            raise PackError(f"{p}: missing")
        doc = _read_yaml(p)
        if not isinstance(doc, dict):
            raise PackError(f"{p}: not a mapping")
        return doc

    def openapi(self, n: int) -> dict[str, Any]:
        """Stage n's sliced, stripped OpenAPI (what the agent sees and `api` validates)."""
        if n not in self._openapi_cache:
            try:
                self._openapi_cache[n] = slice_openapi(self.raw_openapi(n), n)
            except SliceError as e:
                raise PackError(f"{self.stage(n).openapi_path}: {e}") from e
        return json.loads(json.dumps(self._openapi_cache[n]))

    def openapi_yaml(self, n: int) -> str:
        return yaml.safe_dump(self.openapi(n), sort_keys=False, allow_unicode=True)

    # -- retirement -----------------------------------------------------------
    def retirements(self, upto: int) -> list[Retires]:
        return [s.retires for s in self.stages_upto(upto) if s.retires is not None]

    def retired_by(self, test_id: str, upto: int) -> Retires | None:
        for r in self.retirements(upto):
            if r.matches(test_id):
                return r
        return None

    def retired_ids(self, ids: Iterable[str], upto: int) -> set[str]:
        rs = self.retirements(upto)
        return {i for i in ids if any(r.matches(i) for r in rs)}

    # -- mutants --------------------------------------------------------------
    def mutants(self) -> list[Mutant]:
        p = self.root / "mutants" / "mutants.yaml"
        if not p.exists():
            return []
        data = _read_yaml(p) or []
        if not isinstance(data, list):
            raise PackError(f"{p}: expected a list")
        out = []
        seen = set()
        for i, m in enumerate(data):
            if not isinstance(m, dict):
                raise PackError(f"{p}[{i}]: expected a mapping")
            missing = {"name", "base", "expect_failing"} - set(m)
            if missing:
                raise PackError(f"{p}[{i}]: missing {sorted(missing)}")
            name, base, ef = m["name"], m["base"], m["expect_failing"]
            if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_]+", name):
                raise PackError(f"{p}[{i}]: bad name {name!r}")
            if name in seen:
                raise PackError(f"{p}[{i}]: duplicate mutant {name!r}")
            seen.add(name)
            if isinstance(base, int):
                base = f"{base:02d}"
            if not isinstance(base, str) or not re.fullmatch(r"\d{2}", base):
                raise PackError(f"{p}[{i}]: base must be a two-digit stage like '01'")
            caught_by = m.get("caught_by")
            if caught_by not in (None, *CAUGHT_BY):
                raise PackError(f"{p}[{i}]: caught_by must be one of {list(CAUGHT_BY)}")
            if extra := set(m) - {"name", "base", "expect_failing", "caught_by"}:
                raise PackError(f"{p}[{i}]: unknown keys {sorted(extra)}")
            if not isinstance(ef, list) or not all(isinstance(x, str) for x in ef):
                raise PackError(f"{p}[{i}]: expect_failing must be a list of test ids")
            if not ef and caught_by is None:
                raise PackError(f"{p}[{i}]: expect_failing must be non-empty unless caught_by is set")
            out.append(Mutant(name, base, tuple(ef), self.root / "mutants" / f"{name}.patch", caught_by))
        return out

    # -- validation -----------------------------------------------------------
    def validate(self) -> list[str]:
        """Problems that make the pack unusable. Empty list = sound."""
        problems: list[str] = []
        for st in self.stages:
            if not st.dir.is_dir():
                problems.append(f"{st.dir}: stage directory missing")
                continue
            try:
                self.render_ticket(st.number)
            except PackError as e:
                problems.append(str(e))
            try:
                sliced = self.openapi(st.number)
                for ref in dangling_refs(sliced):
                    problems.append(f"{st.openapi_path}: dangling $ref {ref} at stage {st.number}")
            except PackError as e:
                problems.append(str(e))
            try:
                st.retires  # noqa: B018
            except PackError as e:
                problems.append(str(e))
        try:
            for m in self.mutants():
                if not m.patch.exists():
                    problems.append(f"{m.patch}: patch missing for mutant {m.name}")
                for t in m.expect_failing:
                    if not TEST_ID_RE.match(t.replace("*", "x").replace("?", "x")):
                        problems.append(f"mutant {m.name}: {t!r} is not a test id or glob")
        except PackError as e:
            problems.append(str(e))
        return problems


def _pack_schema() -> dict[str, Any]:
    return json.loads(PACK_SCHEMA.read_text())


def validate_pack_yaml(data: Any, source: str = "pack.yaml") -> None:
    errors = sorted(
        jsonschema.Draft202012Validator(_pack_schema()).iter_errors(data),
        key=lambda e: list(e.absolute_path),
    )
    if errors:
        msgs = "; ".join(f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in errors)
        raise PackError(f"{source}: does not match pack.schema.json: {msgs}")


def load_pack(path: str | Path) -> Pack:
    root = Path(path).resolve()
    if root.is_file():
        root = root.parent
    p = root / "pack.yaml"
    if not p.exists():
        raise PackError(f"{p}: missing")
    data = _read_yaml(p)
    validate_pack_yaml(data, str(p))
    return Pack(root, data)


def find_pack_root(start: Path) -> Path | None:
    """Nearest ancestor directory (inclusive) that holds a pack.yaml."""
    start = Path(start).resolve()
    for d in [start, *start.parents]:
        if (d / "pack.yaml").is_file():
            return d
    return None

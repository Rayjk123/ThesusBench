"""Static code metrics (R4), from the main spec's "Code quality over time":

* erosion: the share of cyclomatic-complexity mass in functions with CCN > 10
  (sum of CCN over functions with CCN > 10, divided by the sum of CCN over all functions;
  0 when there are no functions). CCN per function comes from lizard.
* verbosity: flagged or duplicated lines as a share of all lines.
  - all lines: non-blank lines of the source files measured.
  - duplicated: a line inside any window of 6 consecutive significant lines (after
    whitespace normalisation) that occurs more than once in the repo, counted in every
    occurrence. Significant = not blank, not comment-only, not a lone bracket or keyword.
  - flagged: commented-out code (a comment line whose text parses as Python or looks like a
    JS statement).
* loc: lizard's NLOC summed over the files (code lines, no comments or blanks).

Measured files: .py .js .mjs .cjs .jsx .ts .tsx under the repo, skipping .git,
node_modules, virtualenvs, build output and caches.
"""
from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path
from typing import Any

import lizard

EXTS = {".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".next", "coverage",
             ".pytest_cache", ".mypy_cache", "site-packages"}
CCN_LIMIT = 10
WINDOW = 6
TRIVIAL = re.compile(r"^([\]\)\}\[\(\{;,]+|pass|else:?|try:|finally:|break;?|continue;?|return;?|\}\s*else\s*\{|"
                     r"\}\);?|end|\"\"\"|''')$")
JS_STMT = re.compile(r"^(const|let|var|function|return|import|export|if\s*\(|for\s*\(|while\s*\(|await |"
                     r"[\w.$\[\]]+\s*=[^=]|[\w.$]+\(.*\);?$)")


def source_files(repo: Path) -> list[Path]:
    out = []
    for p in sorted(Path(repo).rglob("*")):
        if p.suffix in EXTS and p.is_file() and not any(part in SKIP_DIRS for part in p.relative_to(repo).parts):
            out.append(p)
    return out


def _comment_text(line: str, py: bool) -> str | None:
    s = line.strip()
    if py and s.startswith("#"):
        return s[1:].strip()
    if not py and s.startswith("//"):
        return s[2:].strip()
    return None


def _looks_like_code(text: str, py: bool) -> bool:
    if len(text) < 4 or text.endswith((".", "!", "?")) and " " in text and not text.endswith(");"):
        return False
    if py:
        if re.match(r"^[A-Za-z ,'\-]+$", text):   # prose
            return False
        try:
            ast.parse(text)
            return True
        except SyntaxError:
            return False
    return bool(JS_STMT.match(text))


def analyze(repo: Path) -> dict[str, Any]:
    repo = Path(repo)
    files = source_files(repo)
    ccn_all = ccn_high = 0
    nfunc = nhigh = loc = 0
    total_lines = 0
    flagged: set[tuple[int, int]] = set()
    sig: list[tuple[int, int, str]] = []   # (file idx, line no, normalised) for significant lines
    per_file_sig: list[list[tuple[int, str]]] = []
    for fi, f in enumerate(files):
        try:
            text = f.read_text(errors="replace")
        except OSError:
            per_file_sig.append([])
            continue
        info = lizard.analyze_file.analyze_source_code(str(f), text)
        loc += info.nloc
        for fn in info.function_list:
            nfunc += 1
            ccn_all += fn.cyclomatic_complexity
            if fn.cyclomatic_complexity > CCN_LIMIT:
                ccn_high += fn.cyclomatic_complexity
                nhigh += 1
        py = f.suffix == ".py"
        rows = []
        for ln, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            total_lines += 1
            ct = _comment_text(line, py)
            if ct is not None:
                if _looks_like_code(ct, py):
                    flagged.add((fi, ln))
                continue
            norm = " ".join(line.split())
            if TRIVIAL.match(norm):
                continue
            rows.append((ln, norm))
        per_file_sig.append(rows)
    windows: dict[str, list[tuple[int, int]]] = {}
    for fi, rows in enumerate(per_file_sig):
        for i in range(len(rows) - WINDOW + 1):
            h = hashlib.sha1("\n".join(r[1] for r in rows[i:i + WINDOW]).encode()).hexdigest()
            windows.setdefault(h, []).append((fi, i))
    dup: set[tuple[int, int]] = set()
    for occ in windows.values():
        if len(occ) > 1:
            for fi, i in occ:
                for ln, _ in per_file_sig[fi][i:i + WINDOW]:
                    dup.add((fi, ln))
    bad = dup | flagged
    return {
        "erosion": round(ccn_high / ccn_all, 4) if ccn_all else 0.0,
        "verbosity": round(len(bad) / total_lines, 4) if total_lines else 0.0,
        "loc": int(loc),
        "files": len(files),
        "functions": nfunc,
        "functions_over_ccn10": nhigh,
        "duplicated_lines": len(dup),
        "flagged_lines": len(flagged),
        "lines": total_lines,
    }

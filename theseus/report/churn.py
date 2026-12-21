"""Diagnostic source churn from frozen Git trees. Never consult the working files."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path


def change_stats(run_dir: Path, stage: int, commit: str | None, *,
                 first_commit: str | None = None) -> dict[str, int | float | None] | None:
    """Diff a submission against its ticket, or the first attempt's ticket for a whole stage.

    Count physical text lines, including comments and blanks. A path move counts as a
    deletion and addition. Missing evidence is different from an unchanged submission.
    """
    repo = run_dir / "repo"
    if repo.is_symlink() or not (repo / ".git").is_dir() or (repo / ".git").is_symlink():
        return None
    first = commit if first_commit is None else first_commit
    if not all(isinstance(c, str) and re.fullmatch(r"[0-9a-f]{7,64}", c) for c in (first, commit)):
        return None

    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", "--no-replace-objects", "--git-dir=.git", *args], cwd=repo,
            input=b"", capture_output=True, check=True, timeout=10,
        ).stdout

    def counts(before: str, after: str) -> tuple[int, int, int]:
        # Use the static analysis file set. Ticket, OpenAPI and INFRA are never source.
        from theseus.metrics.static import EXTS, SKIP_DIRS

        rows = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--numstat", "-z",
                   before, after, "--", *("*" + ext for ext in sorted(EXTS)))
        added = deleted = files = 0
        for row in rows.split(b"\0"):
            if not row:
                continue
            plus, minus, name = row.split(b"\t", 2)
            if plus == b"-" or SKIP_DIRS.intersection(Path(name.decode(errors="replace")).parts):
                continue
            files += 1
            added += int(plus)
            deleted += int(minus)
        return added, deleted, files

    try:
        expected = f"theseus: stage {stage:02d} submission".encode()
        for revision in {first, commit}:
            if git("log", "-1", "--format=%s", revision, "--").strip() != expected:
                return None
        if first != commit:
            git("merge-base", "--is-ancestor", first, commit)
        # Agents may make intermediate commits, so submission^ need not be the ticket.
        ticket = git("log", "--first-parent", "-1", "--format=%H",
                     f"--grep=^theseus: stage {stage:02d} ticket$", first, "--").strip().decode()
        if not ticket:
            return None
        empty = git("hash-object", "-t", "tree", "--stdin").strip().decode()
        baseline, _, _ = counts(empty, ticket)
        added, deleted, files = counts(ticket, commit)
    except (OSError, subprocess.SubprocessError, ValueError, ImportError):
        return None
    return {"added": added, "deleted": deleted, "files": files, "baseline_lines": baseline,
            "rewrite_fraction": round(deleted / baseline, 4) if baseline else None}

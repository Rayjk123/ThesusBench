import subprocess

from theseus.report.churn import change_stats


def test_churn(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=test", "-c", "user.email=test@example.org",
                                        "-c", "commit.gpgsign=false", *args], cwd=repo, text=True).strip()

    def save(message):
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", message)
        return git("rev-parse", "--short=12", "HEAD")

    git("init", "-q")
    save("theseus: stage 01 ticket")
    app = repo / "app.py"
    app.write_text("a\nb\n")
    initial = save("theseus: stage 01 submission")
    assert change_stats(tmp_path, 1, initial) == {
        "added": 2, "deleted": 0, "files": 1, "baseline_lines": 0, "rewrite_fraction": None}
    save("theseus: stage 02 ticket")
    app.write_text("a\nc\n")
    save("agent edit")
    (repo / "TICKET.md").write_text("edited")
    (repo / "dist").mkdir()
    (repo / "dist/generated.js").write_text("ignored")
    first = save("theseus: stage 02 submission")
    save("theseus: stage 02 ticket")
    (repo / "new\tfile.ts").write_text("extra")
    final = save("theseus: stage 02 submission")
    app.write_text("uncommitted")
    assert change_stats(tmp_path, 2, final) == {
        "added": 1, "deleted": 0, "files": 1, "baseline_lines": 2, "rewrite_fraction": 0}
    assert change_stats(tmp_path, 2, final, first_commit=first) == {
        "added": 2, "deleted": 1, "files": 2, "baseline_lines": 2, "rewrite_fraction": 0.5}
    assert change_stats(tmp_path, 1, final) is None
    save("theseus: stage 03 ticket")
    same = save("theseus: stage 03 submission")
    assert change_stats(tmp_path, 3, same)["files"] == 0
    assert change_stats(tmp_path, 3, final) is None
    assert change_stats(tmp_path, 2, "--help") is None


def test_missing_repo(tmp_path):
    (tmp_path / "repo").mkdir()
    assert change_stats(tmp_path, 1, "abcdef123456") is None

"""sync-pull 不受呼叫端的 GIT_INDEX_FILE、GIT_DIR 等變數影響；指向別的 repo 時停下。

以子行程執行真實腳本；clone 以 GIT_CONFIG_* 的 url.insteadOf 導到本機假上游，
GIT_ALLOW_PROTOCOL=file 使導向失效時也連不到公開 repo。
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "sync-claude-pull.py"
REPO_URL = "https://github.com/tarrragon/claude.git"


def git(cwd: Path, *args: str, check: bool = True, **env: str) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, env={**clean, **env}, capture_output=True, text=True, check=check,
    )


def out(cwd: Path, *args: str, **env: str) -> str:
    return git(cwd, *args, **env).stdout.strip()


def write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def commit(repo: Path) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "c", "--allow-empty")
    return out(repo, "rev-parse", "HEAD")


class Box:
    def __init__(self, tmp: Path, tracked: bool = True) -> None:
        self.tmp, self.upstream, self.project = tmp, tmp / "up", tmp / "project"
        self.upstream.mkdir()
        git(self.upstream, "init", "-q")
        write(self.upstream, {"VERSION": "1.0.0\n", "rules/a.md": "a1\n"})
        base = commit(self.upstream)
        git(self.upstream, "tag", "v1.0.0")
        write(self.project, {".claude/VERSION": "1.0.0\n", ".claude/rules/a.md": "a1\n", "app.txt": "1\n"})
        write(self.upstream, {"VERSION": "1.1.0\n", "rules/a.md": "a2\n"})
        head = commit(self.upstream)
        git(self.upstream, "tag", "v1.1.0")
        if not tracked:
            write(self.project, {".gitignore": ".claude/*\n!.claude/sync-base.json\n"})
        locked = base if tracked else head
        write(self.project, {".claude/sync-base.json": json.dumps({"last_synced_base_sha": locked})})
        git(self.project, "init", "-q", "-b", "main")
        commit(self.project)

    @property
    def env(self) -> dict[str, str]:
        return {
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{self.upstream}.insteadOf",
            "GIT_CONFIG_VALUE_0": REPO_URL, "GIT_ALLOW_PROTOCOL": "file",
            "SKILL_SYNC_REPO": str(self.tmp / "none"), "TMPDIR": str(self.tmp),
        }

    def run(self, *args: str, cwd: Path | None = None, **env: str) -> subprocess.CompletedProcess:
        clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args], cwd=cwd or self.project,
            env={**clean, **self.env, **env}, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120,
        )

    def stage_mine(self) -> tuple[str, str]:
        write(self.project, {"mine.txt": "m\n"})
        git(self.project, "add", "mine.txt")
        return self.index_and_head()

    def index_and_head(self) -> tuple[str, str]:
        tree = git(self.project, "write-tree", check=False)
        return tree.stdout.strip() or tree.stderr, out(self.project, "rev-parse", "HEAD")

    def rule(self) -> str:
        return (self.project / ".claude/rules/a.md").read_text(encoding="utf-8")


def test_pull_without_inherited_variables_uses_redirected_upstream(tmp_path):
    """對照：只帶 GIT_CONFIG_* 的導向；它們被一併移除時本案例須紅。"""
    box = Box(tmp_path)

    result = box.run()

    assert result.returncode == 0, result.stdout + result.stderr
    assert box.rule() == "a2\n"


def test_absolute_index_file_leaves_project_index_alone(tmp_path):
    box = Box(tmp_path)
    before = box.stage_mine()

    result = box.run(GIT_INDEX_FILE=str(box.project / ".git/index"))

    assert result.returncode == 0, result.stdout + result.stderr
    assert box.rule() == "a2\n"
    assert box.index_and_head() == before
    assert git(box.project, "status", check=False).returncode == 0


def test_install_with_absolute_index_file(tmp_path):
    box = Box(tmp_path, tracked=False)
    before = box.stage_mine()

    result = box.run("--install", GIT_INDEX_FILE=str(box.project / ".git/index"))

    assert result.returncode == 0, result.stdout + result.stderr
    assert box.rule() == "a2\n"
    assert box.index_and_head() == before
    assert git(box.project, "status", check=False).returncode == 0


@pytest.mark.parametrize("names", [("GIT_DIR",), ("GIT_DIR", "GIT_WORK_TREE"), ("GIT_CONFIG",)])
def test_own_repo_variables_do_not_break_pull(tmp_path, names):
    box = Box(tmp_path)
    values = {
        "GIT_DIR": str(box.project / ".git"), "GIT_WORK_TREE": str(box.project),
        "GIT_CONFIG": str(box.project / ".git/config"),
    }
    config = (box.project / ".git/config").read_bytes()

    result = box.run(**{name: values[name] for name in names})

    assert result.returncode == 0, result.stdout + result.stderr
    assert box.rule() == "a2\n"
    assert (box.project / ".git/config").read_bytes() == config


@pytest.mark.parametrize("linked", [False, True])
def test_pull_inside_commit_hook(tmp_path, linked):
    box = Box(tmp_path)
    checkout = box.project
    if linked:
        checkout = tmp_path / "linked"
        git(box.project, "worktree", "add", "-q", "-b", "side", str(checkout))
    log = tmp_path / "hook.log"
    exports = " ".join(f"{k}={shlex.quote(v)}" for k, v in box.env.items())
    hook = box.project / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(
        f"#!/bin/sh\n{exports} {shlex.quote(sys.executable)} {shlex.quote(str(SCRIPT))} "
        f"> {shlex.quote(str(log))} 2>&1\necho rc=$? >> {shlex.quote(str(log))}\nexit 0\n"
    )
    hook.chmod(0o755)
    write(checkout, {"app.txt": "2\n"})

    done = git(checkout, "commit", "-qam", "x", check=False)

    assert log.read_text(encoding="utf-8").endswith("rc=0\n"), log.read_text(encoding="utf-8")
    assert done.returncode == 0, done.stderr
    assert out(checkout, "show", "--name-only", "--format=", "HEAD") == "app.txt"
    assert (checkout / ".claude/rules/a.md").read_text(encoding="utf-8") == "a2\n"


def _detach(box: Box, inside_other_repo: bool) -> tuple[dict[str, str], Path]:
    """把 git 目錄移出專案；專案目錄改放在另一個 repo 內，或完全不在 repo 內。"""
    outer = box.tmp / "outer"
    outer.mkdir()
    if inside_other_repo:
        git(outer, "init", "-q")
        write(outer, {"readme": "r\n"})
        commit(outer)
    git_dir = box.tmp / "detached.git"
    shutil.move(box.project / ".git", git_dir)
    shutil.move(box.project, outer / "proj")
    box.project = outer / "proj"
    return {"GIT_DIR": str(git_dir), "GIT_WORK_TREE": str(box.project)}, outer


@pytest.mark.parametrize("args", [(), ("--commit-delta",)])
@pytest.mark.parametrize("inside_other_repo", [True, False])
def test_git_dir_of_another_repo_stops(tmp_path, args, inside_other_repo):
    box = Box(tmp_path)
    env, outer = _detach(box, inside_other_repo)
    write(box.project, {".claude/rules/a.md": "uncommitted\n"})
    heads = (out(box.project, "rev-parse", "HEAD", **env),)
    if inside_other_repo:
        heads += (out(outer, "rev-parse", "HEAD"),)

    result = box.run(*args, **env)

    assert result.returncode == 1, result.stdout
    assert "GIT_DIR" in result.stderr and "unset GIT_DIR GIT_WORK_TREE" in result.stderr
    assert box.rule() == "uncommitted\n"
    after = (out(box.project, "rev-parse", "HEAD", **env),)
    if inside_other_repo:
        after += (out(outer, "rev-parse", "HEAD"),)
        assert out(outer, "branch", "--list", "chore/*") == ""
    assert after == heads


def test_relative_git_dir_from_subdirectory(tmp_path):
    box = Box(tmp_path)
    write(box.project, {"src/x.txt": "x\n"})
    commit(box.project)

    result = box.run(cwd=box.project / "src", GIT_DIR="../.git", GIT_WORK_TREE="..")

    assert result.returncode == 0, result.stdout + result.stderr
    assert box.rule() == "a2\n"


@pytest.mark.parametrize("args, code", [((), 1), (("--resolve-done",), 0)])
def test_without_git(tmp_path, args, code):
    box = Box(tmp_path)

    result = box.run(*args, PATH=str(tmp_path / "no-bin"))

    assert result.returncode == code, result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    assert ("無法取得 git 本地環境變數清單" in result.stderr) is (code == 1)

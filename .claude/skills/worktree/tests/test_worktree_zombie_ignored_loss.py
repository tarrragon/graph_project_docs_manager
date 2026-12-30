"""殭屍 worktree 清理前的被忽略檔檢查（真實 tmp git repo 與 worktree）。

有無法還原的被忽略檔、或讀不到時保留；沒有被忽略檔、只有 scratch/ 自用檔時照常清除。
"""

import importlib.util
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

_SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_SKILL_DIR / "scripts"))

import ignored_loss  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "worktree_zombie_cleanup_hook", _SKILL_DIR / "hooks" / "worktree-zombie-cleanup-hook.py"
)
hook = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hook)

_DEAD_PID = 999999


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def zombie(tmp_path, monkeypatch):
    """回傳 (repo, worktree)：鎖的 pid 已死、mtime 兩小時前的 agent worktree。"""
    monkeypatch.setattr(hook, "_deadline", None)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text(".env\nscratch/\nprivate/\n.claude/worktrees/\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "base")
    wt = repo / ".claude" / "worktrees" / "agent-x"
    _git(repo, "worktree", "add", "-q", "-b", "worktree-agent-x", str(wt), "main")
    _git(repo, "worktree", "lock", "--reason",
         "claude agent agent-x (pid {})".format(_DEAD_PID), str(wt))
    return repo, wt


def _process(repo, wt):
    old = time.time() - 2 * 60 * 60
    os.utime(wt, (old, old))
    return hook.process_worktree(repo, wt, time.time(), logging.getLogger("test-wzi"))


def test_env_file_keeps_worktree_and_is_listed(zombie):
    repo, wt = zombie
    (wt / ".env").write_text("SECRET=1\n")

    result = _process(repo, wt)

    assert (wt / ".env").is_file()
    assert result["action"] == "keep-loss"
    summary = hook.summarize([result])
    assert "agent-x" in summary and ".env" in summary
    assert "已清理" not in summary


def test_no_ignored_files_is_removed(zombie):
    repo, wt = zombie

    result = _process(repo, wt)

    assert not wt.exists()
    assert result["action"] == "clean" and result["success"] is True


def test_scratch_only_is_removed_and_listed(zombie):
    repo, wt = zombie
    (wt / "scratch").mkdir()
    (wt / "scratch" / "a.md").write_text("note\n")

    result = _process(repo, wt)

    assert not wt.exists()
    assert "scratch/a.md" in hook.summarize([result])


def _raise_unavailable(monkeypatch):
    def fail(*args, **kwargs):
        raise ignored_loss.IgnoredFilesUnavailable("逾時")

    monkeypatch.setattr(ignored_loss, "removal_findings", fail)


def _break_import(monkeypatch):
    monkeypatch.setitem(sys.modules, "ignored_loss", None)


def _exhaust_budget(monkeypatch):
    monkeypatch.setattr(hook, "budgeted_timeout", lambda base: None)
    monkeypatch.setattr(hook, "is_worktree_dirty", lambda path: False)


@pytest.mark.parametrize(
    "break_check,expected",
    [(_raise_unavailable, "逾時"), (_break_import, "ModuleNotFoundError"), (_exhaust_budget, "期限不足")],
)
def test_unknown_losses_keep_worktree(zombie, monkeypatch, break_check, expected):
    repo, wt = zombie
    break_check(monkeypatch)

    result = _process(repo, wt)

    assert wt.is_dir()
    assert result["action"] == "keep-loss"
    assert expected in hook.summarize([result])


def test_unreadable_ignored_directory_keeps_worktree(zombie):
    repo, wt = zombie
    locked_dir = wt / "private"
    locked_dir.mkdir()
    (locked_dir / "key.txt").write_text("k\n")
    locked_dir.chmod(0)
    try:
        result = _process(repo, wt)
    finally:
        if locked_dir.exists():
            locked_dir.chmod(0o755)

    assert wt.is_dir()
    assert result["action"] == "keep-loss"
    assert "讀不到被忽略的檔" in result["reason"]


def test_registered_check_applies_without_changing_hook(zombie, monkeypatch):
    repo, wt = zombie

    def fake_check(ctx):
        return ignored_loss.LossFinding("個框架檔有本地修改", ["x.py"])

    monkeypatch.setattr(ignored_loss, "LOSS_CHECKS", [*ignored_loss.LOSS_CHECKS, fake_check])

    result = _process(repo, wt)

    assert wt.is_dir()
    assert "1 個框架檔有本地修改：x.py" in hook.summarize([result])


def test_summary_marks_the_rest_and_gives_next_step(zombie):
    repo, wt = zombie
    (wt / "private").mkdir()
    for n in range(7):
        (wt / "private" / f"{n}.txt").write_text("k\n")

    summary = hook.summarize([_process(repo, wt)])

    assert wt.is_dir() and "另有 2 個" in summary
    assert "worktree cleanup --branch worktree-agent-x --discard-ignored" in summary

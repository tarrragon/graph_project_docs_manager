"""新格式票號的分支名、worktree 建立與合併、保留分支判定，逐案以舊格式票號對照。

建立與合併在暫存 git repo 以子行程執行 worktree_manager.py。
"""

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

_CLAUDE_DIR = Path(__file__).resolve().parents[3]
_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
for _path in (_SCRIPTS_DIR, _CLAUDE_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import worktree_manager  # noqa: E402
from lib.reserved_branch import find_reservation  # noqa: E402

_LOGGER = logging.getLogger("test-id-format-branches")
_TICKETS = Path("docs/work-logs/v4/v4.0/v4.0.0/tickets")


def _new(tag: str, seq: str) -> str:
    # 由片段組裝，避免原始碼出現完整的新格式票號
    return "-".join([tag, seq])


IDS = {
    "legacy": {"main": "-".join(["4.0.0", "W1", "001"]), "current": "-".join(["4.0.0", "W1", "002"])},
    "new": {"main": _new("K7M", "0001"), "current": _new("P2X", "0001")},
}


@pytest.fixture(params=sorted(IDS))
def fmt(request) -> str:
    return request.param


@pytest.mark.parametrize("suffix", ["", ".1", ".1.2"])
def test_branch_name_round_trip(fmt, suffix):
    ticket_id = IDS[fmt]["main"] + suffix
    assert worktree_manager.is_valid_ticket_id(ticket_id)
    branch = worktree_manager.derive_branch_name(ticket_id)
    assert branch == f"feat/{ticket_id}"
    assert worktree_manager.extract_ticket_id_from_branch(branch) == ticket_id


def _env(tmp_path: Path, repo: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.pop("SKILL_CLI_CALLER_CWD", None)
    env.update(
        CLAUDE_PROJECT_DIR=str(repo),
        HOOK_LOGS_DIR=str(tmp_path / "hook-logs"),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
    )
    # merge 以 PATH 上的 `ticket` 讀票狀態；暫存 repo 沒有框架，指向本 checkout 的 ticket skill
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "ticket"
    shim.write_text(
        f'#!/bin/sh\nexec uv run --quiet --project "{_CLAUDE_DIR / "skills" / "ticket"}" ticket "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env.pop("VIRTUAL_ENV", None)
    return env


def _write_ticket(root: Path, ticket_id: str, status: str, previous_ids=()) -> None:
    folder = root / _TICKETS
    folder.mkdir(parents=True, exist_ok=True)
    previous = "".join(f"- {item}\n" for item in previous_ids)
    block = f"previous_ids:\n{previous}" if previous else ""
    (folder / f"{ticket_id}.md").write_text(
        f"---\nid: {ticket_id}\nstatus: {status}\nversion: 4.0.0\nwave: 1\n{block}---\n\nbody\n",
        encoding="utf-8",
    )


def test_create_commit_and_merge_by_ticket_id(tmp_path, fmt):
    ticket_id = IDS[fmt]["main"]
    repo = tmp_path / "repo"
    repo.mkdir()
    env = _env(tmp_path, repo)

    def git(cwd: Path, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=str(cwd), env=env, capture_output=True, text=True, check=True,
        ).stdout

    def worktree_cli(*args: str) -> str:
        result = subprocess.run(
            [sys.executable, str(_SCRIPTS_DIR / "worktree_manager.py"), *args],
            cwd=str(repo), env=env, capture_output=True, text=True, timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    git(repo, "init", "-q", "-b", "main")
    (repo / "CLAUDE.md").write_text("# test\n", encoding="utf-8")
    _write_ticket(repo, ticket_id, "completed")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")

    worktree_cli("create", ticket_id)
    worktree = tmp_path / f"repo-{ticket_id}"
    assert git(worktree, "branch", "--show-current").strip() == f"feat/{ticket_id}"
    (worktree / "added.txt").write_text("x\n", encoding="utf-8")
    git(worktree, "add", "added.txt")
    git(worktree, "commit", "-q", "-m", "add")

    worktree_cli("merge", ticket_id)

    assert git(repo, "show", "main:added.txt") == "x\n"
    assert git(repo, "log", "-1", "--format=%s", "main").strip() == (
        f"Merge branch 'feat/{ticket_id}' ({ticket_id})"
    )


def test_previous_id_of_pending_ticket_is_reserved(tmp_path, fmt):
    old_id, current_id = IDS[fmt]["main"], IDS[fmt]["current"]
    _write_ticket(tmp_path, current_id, "pending", previous_ids=[old_id])
    assert find_reservation(f"feat/{old_id}", tmp_path, _LOGGER) == current_id

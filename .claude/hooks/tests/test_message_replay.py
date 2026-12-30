"""message_replay 的測試：處置命令照貼時不得被守衛擋下。"""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from message_replay import (  # noqa: E402
    FRAMEWORK_ROOT, extract_commands, replay_commands, replay_message)

WORKTREE_MANAGER = FRAMEWORK_ROOT / ".claude" / "skills" / "worktree" / "scripts" / "worktree_manager.py"
TICKET = "9.9.9-W1-001"
pytestmark = pytest.mark.integration


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(cwd), *args],
        check=True, capture_output=True, text=True).stdout


def _commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-qm", text)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _commit(root, "a.txt", "base")
    _git(root, "checkout", "-q", "-b", "other")
    _commit(root, "a.txt", "branch-side")
    _git(root, "checkout", "-q", "main")
    _commit(root, "a.txt", "main-side")
    return root


def _create_output(repo: Path, monkeypatch, base: str, expected_rc: int) -> str:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "t")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@example.com")
    proc = subprocess.run([sys.executable, str(WORKTREE_MANAGER), "create", TICKET, "--base", base],
                          cwd=str(repo), capture_output=True, text=True, timeout=120)
    assert proc.returncode == expected_rc, proc.stdout + proc.stderr
    return proc.stdout


def test_worktree_main_merge_conflict_message_is_replayable(repo, monkeypatch):
    output = _create_output(repo, monkeypatch, base="other", expected_rc=1)
    assert "[阻擋]" in output

    blocked = replay_message(output, repo, placeholders={"<file>": "a.txt"})

    assert [(b.identity, b.command) for b in blocked] == []


def test_worktree_create_success_message_is_replayable(repo, monkeypatch):
    output = _create_output(repo, monkeypatch, base="main", expected_rc=0)
    assert "建立成功" in output

    assert [(b.identity, b.command) for b in replay_message(output, repo)] == []


def test_known_blocked_command_is_reported_for_both_identities(repo, tmp_path):
    """正向對照：切到別的目錄、單獨一行的 cd 對兩種身分都被擋。"""
    blocked = replay_commands([f"cd {tmp_path}"], repo)

    assert [b.identity for b in blocked] == ["主線程", "代理人"]
    assert all(b.reason for b in blocked)


def test_identities_can_differ(repo, tmp_path):
    """沒有平台開關時，cd 接 && 只擋主線程，所以兩種身分都要跑。

    開關 CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR 由 conftest 的
    clear_caller_maintain_cwd 清除，守衛子行程繼承清過的環境。
    """
    blocked = replay_commands([f"cd {tmp_path} && git status"], repo)

    assert [b.identity for b in blocked] == ["主線程"]


def test_extract_commands_reads_lines_and_inline_code():
    output = ("請手動處理：\n  git -C /w status    # 檢視\n  - $ git -C /w add <file>\n"
              "  GIT_EDITOR=true git -C /w merge --continue\n或執行 `git -C /w merge --abort` 放棄\n")

    assert extract_commands(output, {"<file>": "a.txt"}) == [
        "git -C /w status", "git -C /w add a.txt",
        "GIT_EDITOR=true git -C /w merge --continue", "git -C /w merge --abort"]


@pytest.mark.parametrize("output", ["沒有命令的說明文字", "  git add <file>"])
def test_extract_commands_rejects_empty_or_unfilled(output):
    with pytest.raises(ValueError):
        extract_commands(output)

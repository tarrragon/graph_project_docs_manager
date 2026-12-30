"""兩支 worktree 提醒只逐一列出與本命令或本票有關者，其餘只印件數。

以真實 git repo 與子行程執行 hook，不 mock git。
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
CHECK = HOOKS / "worktree-branch-check-hook.py"
REMINDER = HOOKS / "worktree-merge-reminder-hook.py"
HEAD_WARNING = "主倉庫 HEAD 未指向預期的合併目標分支"


def _git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.email=t@e.x", "-c", "user.name=t", *args],
        cwd=cwd, check=True, capture_output=True,
    )


def _make_repo(path):
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(path, "commit", "-q", "--allow-empty", "-m", "init")
    return path


def _add_worktree(repo, name, branch, subject="work"):
    """建 linked worktree，並在其分支上提交一筆 main 沒有的變更。"""
    path = repo.parent / name
    _git(repo, "worktree", "add", "-q", str(path), "-b", branch)
    (path / f"{name}.txt").write_text("x", encoding="utf-8")
    _git(path, "add", f"{name}.txt")
    _git(path, "commit", "-q", "-m", subject)
    return path


@pytest.fixture
def repo(tmp_path):
    root = _make_repo(tmp_path / "repo")
    _add_worktree(root, "wt-one", "feat/0.0.0-W1-001")
    _add_worktree(root, "wt-two", "feat/0.0.0-W1-002")
    _add_worktree(root, "wt-agent", "worktree-agent-x", "fix(0.0.0-W1-001): 修正")
    return root


def _context(hook, cwd, command, event):
    # hook 日誌寫到 repo 之外，免得被算成未提交變更
    state = Path(cwd).parent / "hook-state"
    state.mkdir(exist_ok=True)
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(state), "HOOK_TEST_ISOLATION": "1"}
    payload = {
        "hook_event_name": event, "tool_name": "Bash", "cwd": str(cwd),
        "tool_input": {"command": command}, "tool_response": {"stdout": "已完成"},
    }
    result = subprocess.run(
        [sys.executable, str(hook)], input=json.dumps(payload), cwd=cwd,
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    if not result.stdout.strip():
        return ""
    return json.loads(result.stdout)["hookSpecificOutput"].get("additionalContext", "")


def _check(cwd, command):
    return _context(CHECK, cwd, command, "PreToolUse")


def _complete(cwd, args):
    return _context(REMINDER, cwd, f"ticket track {args}", "PostToolUse")


# ---- branch-check ----


def test_push_of_main_is_silent_when_only_others_are_unmerged(repo):
    assert _check(repo, "git push origin main") == ""


def test_push_of_named_branch_lists_it_and_counts_the_rest(repo):
    context = _check(repo, "git push origin feat/0.0.0-W1-001")
    assert "  - feat/0.0.0-W1-001" in context
    assert "feat/0.0.0-W1-002" not in context
    assert "未合併分支 2 個" in context
    assert "/worktree status" in context


def test_uncommitted_change_in_merged_branch_worktree_is_listed(repo):
    (repo.parent / "wt-two" / "left.txt").write_text("x", encoding="utf-8")
    context = _check(repo, "git merge feat/0.0.0-W1-002")
    assert "wt-two [feat/0.0.0-W1-002]: 1 個未提交變更" in context
    assert _check(repo, "git push origin main") == ""


def test_merge_inside_linked_worktree_has_no_head_warning(repo):
    """隔離派發的代理人在自己的 worktree 合併 main：沒有輸出；有未提交變更時才列出。"""
    worktree = repo.parent / "wt-one"
    assert _check(worktree, "git merge main") == ""
    (worktree / "left.txt").write_text("x", encoding="utf-8")
    context = _check(worktree, "git merge main")
    assert HEAD_WARNING not in context
    assert "wt-one [feat/0.0.0-W1-001]: 1 個未提交變更" in context


def test_merge_in_main_checkout_off_main_still_warns(repo):
    """對照：主倉庫 HEAD 不在 main 時，在主倉庫或以 -C 指向主倉庫合併都要警告。"""
    _git(repo, "checkout", "-q", "-b", "develop")
    assert HEAD_WARNING in _check(repo, "git merge feat/0.0.0-W1-001")
    assert HEAD_WARNING in _check(
        repo.parent / "wt-one", f"git -C {repo} merge feat/0.0.0-W1-001")


def test_merge_in_another_repo_is_not_checked(repo, tmp_path):
    other = _make_repo(tmp_path / "other")
    _git(other, "checkout", "-q", "-b", "develop")
    assert HEAD_WARNING not in _check(repo, f"git -C {other} merge main")


# ---- merge-reminder ----


def test_complete_lists_own_worktrees_and_counts_the_rest(repo):
    """分支名與提交標題兩種關聯都列出。"""
    context = _complete(repo, "complete 0.0.0-W1-001")
    assert "分支: feat/0.0.0-W1-001" in context
    assert "分支: worktree-agent-x" in context
    assert "0.0.0-W1-002" not in context
    assert "另有與本次結案無關的 worktree：未合併 1。查詢：/worktree status" in context


@pytest.mark.parametrize("args", ["complete 0.0.0-W1-009", "batch-complete --wave 1"])
def test_complete_without_related_worktree_prints_only_counts(repo, args):
    context = _complete(repo, args)
    assert context == "另有與本次結案無關的 worktree：未合併 3。查詢：/worktree status"


def test_child_ticket_counts_as_related_to_parent_only(tmp_path):
    root = _make_repo(tmp_path / "repo")
    _add_worktree(root, "wt-child", "feat/0.0.0-W1-010.1")
    assert "分支: feat/0.0.0-W1-010.1" in _complete(root, "complete 0.0.0-W1-010")
    assert "分支: feat/0.0.0-W1-010.1" not in _complete(root, "complete 0.0.0-W1-010.2")


def test_merged_agent_worktree_is_related_by_tip_subject(repo):
    """已合併的匿名分支以最新提交標題對應票號，列入清理建議。"""
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "worktree-agent-x")
    context = _complete(repo, "complete 0.0.0-W1-001")
    assert "建議清理" in context
    assert "/worktree cleanup --branch worktree-agent-x" in context
    assert "可清理 1" in _complete(repo, "complete 0.0.0-W1-002")

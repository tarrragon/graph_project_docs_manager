"""SessionStart 列出沒有進版控的專案宣告檔.

以真實 hook 腳本餵 stdin，專案是 tmp_path 的拋棄式 repo；判定函式另以 lib 直接呼叫。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CLAUDE_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CLAUDE_DIR))

from lib.project_declarations import DECLARATIONS, unversioned_declarations  # noqa: E402

HOOK_PATH = CLAUDE_DIR / "hooks" / "session-start-gitignore-check-hook.py"
GATE = ".claude/project-integration/merge-gate.yaml"
BASE = ".claude/sync-base.json"
MARKER = "個專案宣告檔沒有進版控"


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def write(repo, name, text="x\n"):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q")
    return r


def run_hook(repo):
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(repo)}
    proc = subprocess.run(
        [sys.executable, str(HOOK_PATH)],
        input=json.dumps({"hook_event_name": "SessionStart"}),
        capture_output=True, text=True, cwd=repo, env=env, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def combined(output):
    return (output.get("systemMessage", ""),
            output.get("hookSpecificOutput", {}).get("additionalContext", ""))


def test_table_covers_the_six_declarations():
    assert set(DECLARATIONS) == {
        "project-integration/merge-gate.yaml",
        "project-integration/hook-registry.yaml",
        "project-integration/framework-update-adaptation/last-adapted.md",
        "sync-base.json",
        "sync-preserve.yaml",
        "sync-skills.yaml",
    }


def test_ignored_claude_dir_is_listed_with_status_and_consequence(repo):
    write(repo, ".gitignore", "/.claude/\n")
    write(repo, GATE)
    write(repo, BASE)

    message, context = combined(run_hook(repo))

    for text in (message, context):
        assert f"2 {MARKER}" in text
        assert f"{GATE}（被忽略）：{DECLARATIONS['project-integration/merge-gate.yaml']}" in text
        assert f"{BASE}（被忽略）：{DECLARATIONS['sync-base.json']}" in text
        assert "git add" in text


def test_leftover_ignore_rules_from_earlier_versions_are_listed(repo):
    """前版要求忽略的 sync-preserve.yaml、sync-skills.yaml 規則仍在 .gitignore."""
    write(repo, ".gitignore", ".claude/sync-preserve.yaml\n.claude/sync-skills.yaml\n")
    write(repo, ".claude/sync-preserve.yaml")
    write(repo, ".claude/sync-skills.yaml")

    message, _ = combined(run_hook(repo))

    for name in ("sync-preserve.yaml", "sync-skills.yaml"):
        assert f".claude/{name}（被忽略）：{DECLARATIONS[name]}" in message


def test_untracked_declaration_is_listed(repo):
    write(repo, GATE)

    assert [(p, s) for p, s, _ in unversioned_declarations(repo)] == [(GATE, "未追蹤")]


def test_tracked_declarations_produce_no_section(repo):
    write(repo, ".gitignore", "/.claude/\n")
    write(repo, GATE)
    git(repo, "add", "-f", GATE)

    message, context = combined(run_hook(repo))

    assert unversioned_declarations(repo) == []
    assert MARKER not in message + context


def test_no_declaration_files_returns_empty_even_outside_git(tmp_path):
    assert unversioned_declarations(tmp_path) == []


def test_git_failure_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    write(tmp_path, GATE)

    with pytest.raises(RuntimeError, match="git"):
        unversioned_declarations(tmp_path)


def test_hook_passes_and_shows_reason_when_git_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    write(tmp_path, GATE)

    message, context = combined(run_hook(tmp_path))

    for text in (message, context):
        assert "無法檢查專案宣告檔是否進版控" in text
        assert "not a git repository" in text

"""守衛的判定依賴無法匯入時，仍擋下自己管的命令。

依賴缺失只在拋棄式副本上製造（改名或放衝突標記），守衛以子行程執行、
只餵命令字串，命令內容不會被執行。
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CLAUDE_DIR = Path(__file__).resolve().parents[2]

RESIDUE = "hooks/skill-sync-push-residue-gate-hook.py"
BARE = "hooks/bare-commit-guard-hook.py"
ACCEPTANCE = "skills/ticket/hooks/acceptance-gate-hook.py"

RESIDUE_DEP = "scripts/skill_residue_detector.py"
BARE_DEP = "hooks/bare_commit_guard/messages.py"
ACCEPTANCE_DEP = "hooks/acceptance_checkers"

PUSH_PRIVATE = "skill-sync push demo"
COMMIT = "git commit -m x -- a.txt"
UNCLOSED_COMMIT = 'git commit -m "x'
COMPLETE = "ticket track complete 0.1.0-W1-001"
CLOSE = "ticket track close 0.1.0-W1-001"


@pytest.fixture
def project(tmp_path):
    """拋棄式專案根：只含守衛執行所需的 .claude 內容。"""
    root = tmp_path / "proj"
    claude = root / ".claude"
    ignore = shutil.ignore_patterns(".venv", "__pycache__", "hook-logs", "tests")
    for name in ("hooks", "lib", "scripts", "config", "skills/ticket"):
        shutil.copytree(CLAUDE_DIR / name, claude / name, ignore=ignore)
    (claude / "sync-skills.yaml").write_text("private:\n  - demo\n", encoding="utf-8")
    plain = claude / "skills" / "plain"
    plain.mkdir(parents=True)
    (plain / "SKILL.md").write_text("plain\n", encoding="utf-8")
    return root


def _run(root: Path, hook: str, payload: dict) -> subprocess.CompletedProcess:
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(root), HOOK_TEST_ISOLATION="1")
    env.pop("PYTHONPATH", None)
    return subprocess.run(
        [sys.executable, str(root / ".claude" / hook)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        cwd=root,
        timeout=60,
    )


def _bash(root: Path, hook: str, command: str) -> subprocess.CompletedProcess:
    return _run(root, hook, {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(root),
    })


def _remove_dependency(root: Path, dependency: str) -> None:
    path = root / ".claude" / dependency
    path.rename(path.with_name(path.name + ".gone"))


@pytest.mark.parametrize("hook,dependency,command", [
    (RESIDUE, RESIDUE_DEP, PUSH_PRIVATE.replace("demo", "plain")),
    (BARE, BARE_DEP, COMMIT),
    (ACCEPTANCE, ACCEPTANCE_DEP, COMPLETE),
    (ACCEPTANCE, ACCEPTANCE_DEP, CLOSE),
])
def test_target_command_blocked_when_dependency_missing(project, hook, dependency, command):
    _remove_dependency(project, dependency)

    result = _bash(project, hook, command)

    assert result.returncode == 2, result.stderr


@pytest.mark.parametrize("command", [UNCLOSED_COMMIT, "cd sub && git commit -m x"])
def test_bare_commit_blocks_commit_variants_when_dependency_missing(project, command):
    _remove_dependency(project, BARE_DEP)

    result = _bash(project, BARE, command)

    assert result.returncode == 2, result.stderr


@pytest.mark.parametrize("hook,dependency,command", [
    (RESIDUE, RESIDUE_DEP, "skill-sync push plain"),
    (BARE, BARE_DEP, COMMIT),
    (ACCEPTANCE, ACCEPTANCE_DEP + "/__init__.py", COMPLETE),
])
def test_target_command_blocked_when_dependency_has_conflict_marker(
    project, hook, dependency, command
):
    path = project / ".claude" / dependency
    path.write_text("<<<<<<< HEAD\n" + path.read_text(encoding="utf-8"), encoding="utf-8")

    result = _bash(project, hook, command)

    assert result.returncode == 2, result.stderr


@pytest.mark.parametrize("hook,dependency,command,expected", [
    (RESIDUE, RESIDUE_DEP, "ls", 0),
    (RESIDUE, RESIDUE_DEP, "git checkout HEAD -- .claude/" + RESIDUE_DEP, 0),
    (BARE, BARE_DEP, "ls", 1),
    (BARE, BARE_DEP, "git status", 1),
    (BARE, BARE_DEP, "git checkout HEAD -- .claude/hooks/bare_commit_guard", 1),
    (ACCEPTANCE, ACCEPTANCE_DEP, "ls", 1),
    (ACCEPTANCE, ACCEPTANCE_DEP, "git checkout HEAD -- .claude/" + ACCEPTANCE_DEP, 1),
])
def test_other_command_not_blocked(project, hook, dependency, command, expected):
    _remove_dependency(project, dependency)

    result = _bash(project, hook, command)

    assert result.returncode == expected, result.stderr
    if expected == 1:
        assert "ModuleNotFoundError" in result.stderr


@pytest.mark.parametrize("hook,command,expected", [
    (RESIDUE, "ls", 0),
    (BARE, "ls", 0),
    (ACCEPTANCE, "ls", 0),
    (RESIDUE, PUSH_PRIVATE, 2),
])
def test_exit_codes_unchanged_when_intact(project, hook, command, expected):
    result = _bash(project, hook, command)

    assert result.returncode == expected, result.stderr


def test_gate_reason_names_cause_and_recovery(project):
    _remove_dependency(project, ACCEPTANCE_DEP)

    result = _bash(project, ACCEPTANCE, COMPLETE)

    assert result.returncode == 2, result.stderr
    reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "ModuleNotFoundError" in reason
    assert "acceptance_checkers" in reason


@pytest.mark.parametrize("hook", [
    "hooks/presence-detection-hook.py",
    "hooks/analysis-before-edit-checkpoint-hook.py",
])
def test_unfixed_guards_are_importable(project, hook):
    result = _run(project, hook, {})

    assert "Traceback" not in result.stderr


def test_importability_probe_detects_missing_dependency(project):
    """對照：依賴不在時，上一個測試的判準確實翻紅。"""
    _remove_dependency(project, "config/presence_profiles.py")

    result = _run(project, "hooks/presence-detection-hook.py", {})

    assert "Traceback" in result.stderr


HOOK_PROTECTION_DEP = "hooks/acceptance_checkers/hook_protection_acceptance_checker.py"
PHASE4_REVIEW_DEP = "hooks/acceptance_checkers/phase4_review_checker.py"
_REVIEWED = "Phase 4 審查豁免：單行修正且無邏輯分支：僅調整字串常數\n"
_UNREVIEWED = "只有實作摘要。\n"


def _write_ticket(root: Path, solution_note: str) -> None:
    """COMPLETE 對應的票；solution_note 決定有沒有 Phase 4 審查證據缺項。"""
    directory = root / "docs/work-logs/v0/v0.1/v0.1.0/tickets"
    directory.mkdir(parents=True)
    (directory / "0.1.0-W1-001.md").write_text(
        "---\nid: 0.1.0-W1-001\ntitle: T\ntype: IMP\nstatus: in_progress\n"
        "version: 0.1.0\nwave: 1\npriority: P2\nwhat: w\n"
        "who:\n  current: thyme-python-developer\n  history: {}\n"
        "acceptance:\n- '[x] a'\nchildren: []\nspawned_tickets: []\n---\n\n"
        "# Execution Log\n\n## Problem Analysis\n\n根因已確認。\n\n"
        f"## Solution\n\n### 自檢結果\n\n- [x] 已檢視\n\n{solution_note}\n"
        "## Test Results\n\npytest：3 passed\n\n"
        "## Completion Info\n\n**Completion Time**: (pending)\n",
        encoding="utf-8",
    )


def test_gate_passes_clean_ticket_when_source_checker_missing(project):
    _write_ticket(project, _REVIEWED)
    _remove_dependency(project, HOOK_PROTECTION_DEP)

    result = _bash(project, ACCEPTANCE, COMPLETE)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "hook_protection 檢查失敗，略過該項" in result.stderr


def test_gate_blocks_other_unmet_item_when_source_checker_missing(project):
    _write_ticket(project, _UNREVIEWED)
    _remove_dependency(project, HOOK_PROTECTION_DEP)

    result = _bash(project, ACCEPTANCE, COMPLETE)

    assert result.returncode == 2, result.stdout + result.stderr


def test_gate_blocks_clean_ticket_when_gate_imported_checker_missing(project):
    """對照：gate 自己取用的 checker 缺檔時仍整支擋下。"""
    _write_ticket(project, _REVIEWED)
    _remove_dependency(project, PHASE4_REVIEW_DEP)

    result = _bash(project, ACCEPTANCE, COMPLETE)

    assert result.returncode == 2, result.stdout + result.stderr

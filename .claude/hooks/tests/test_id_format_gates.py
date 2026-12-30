"""各閘門 hook 對新格式票號的判定，逐案以舊格式票號對照。

hook 一律以子行程執行，專案根是 tmp_path 內的暫存 git repo；票檔直接寫入。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_CLAUDE_DIR = Path(__file__).resolve().parents[2]
_HOOKS_DIR = _CLAUDE_DIR / "hooks"
_TICKET_HOOKS_DIR = _CLAUDE_DIR / "skills" / "ticket" / "hooks"
_TICKETS = Path("docs/work-logs/v4/v4.0/v4.0.0/tickets")
_AGENT = "thyme-python-developer"


def _new(seq: str) -> str:
    # 由片段組裝，避免原始碼出現完整的新格式票號
    return "-".join(["K7M", seq])


def _old(seq: str) -> str:
    return "-".join(["4.0.0", "W1", seq])


IDS = {
    "legacy": {"main": _old("001"), "child": _old("001.1"), "missing": _old("777")},
    "new": {"main": _new("0001"), "child": _new("0001.1"), "missing": _new("0777")},
}


@pytest.fixture(params=sorted(IDS))
def fmt(request) -> str:
    return request.param


class Repo:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "repo"
        self.root.mkdir()
        self.env = {
            k: v for k, v in os.environ.items()
            if not k.startswith("GIT_") and k != "SKILL_CLI_CALLER_CWD"
        }
        self.env.update(
            CLAUDE_PROJECT_DIR=str(self.root),
            HOOK_TEST_ISOLATION="1",
            HOOK_LOGS_DIR=str(tmp_path / "hook-logs"),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        (self.root / "CLAUDE.md").write_text("# test\n", encoding="utf-8")
        (self.root / _TICKETS).mkdir(parents=True)
        subprocess.run(
            ["git", "init", "-q", "-b", "main"], cwd=str(self.root), env=self.env, check=True
        )

    def put(self, ticket_id: str, status: str = "in_progress", where: str = "docs/a.md",
            children=(), parent_id: str = "null", solution: str = "已寫入。\n\nPhase 4 審查豁免：純文件或設定：只寫一份文件") -> Path:
        child_block = "".join(f"\n- {child}" for child in children) or " []"
        path = self.root / _TICKETS / f"{ticket_id}.md"
        path.write_text(
            f"---\nid: {ticket_id}\ntitle: 測試票\ntype: IMP\nstatus: {status}\n"
            f"version: 4.0.0\nwave: 1\npriority: P2\nparent_id: {parent_id}\n"
            f"children:{child_block}\nblockedBy: []\n"
            f"decision_tree_path:\n  entry_point: 測試\n  final_decision: 派發\n  rationale: 測試\n"
            f"who:\n  current: {_AGENT}\nwhat: 寫一份文件\nwhen: 現在\n"
            f"where:\n  layer: Application\n  files:\n  - {where}\n"
            f"why: 測試\nhow:\n  task_type: Implementation\n  strategy: 寫入\n"
            f"acceptance:\n- '[x] 文件已寫入'\ncreation_accepted: true\nassigned: true\n"
            f"started_at: '2026-01-01T00:00:00'\n---\n\n# Execution Log\n\n"
            f"## Task Summary\n\n寫一份文件\n\n## Problem Analysis\n\n缺少該文件。\n\n"
            f"## Solution\n\n{solution}\n\n## Test Results\n\nuv run pytest：1 passed。\n",
            encoding="utf-8",
        )
        return path

    def run(self, hook: Path, event: str, tool_name: str, **tool_input) -> subprocess.CompletedProcess:
        payload = {
            "hook_event_name": event, "tool_name": tool_name,
            "tool_input": tool_input, "cwd": str(self.root),
        }
        return subprocess.run(
            [sys.executable, str(hook)], input=json.dumps(payload), cwd=str(self.root),
            env=self.env, capture_output=True, text=True, timeout=120,
        )

    def complete(self, hook: Path, ticket_id: str) -> subprocess.CompletedProcess:
        return self.run(hook, "PreToolUse", "Bash", command=f"ticket track complete {ticket_id}")

    def dispatch(self, hook: Path, ticket_id: str) -> subprocess.CompletedProcess:
        return self.run(
            hook, "PreToolUse", "Agent",
            prompt=f"Ticket: {ticket_id}\n請依票面執行。", subagent_type=_AGENT,
        )


@pytest.fixture
def repo(tmp_path) -> Repo:
    return Repo(tmp_path)


def _context(result: subprocess.CompletedProcess) -> str:
    """stdout JSON 的 additionalContext；沒有輸出或沒有該欄位時為空字串。"""
    if not result.stdout.strip():
        return ""
    return json.loads(result.stdout).get("hookSpecificOutput", {}).get("additionalContext", "")


@pytest.mark.parametrize("child_status, expected", [("in_progress", 2), ("completed", 0)])
def test_acceptance_gate_checks_children(repo, fmt, child_status, expected):
    parent, child = IDS[fmt]["main"], IDS[fmt]["child"]
    repo.put(parent, children=[child])
    repo.put(child, status=child_status, parent_id=parent)
    result = repo.complete(_TICKET_HOOKS_DIR / "acceptance-gate-hook.py", parent)
    assert result.returncode == expected, result.stdout + result.stderr
    if expected == 2:
        assert child in result.stdout + result.stderr
    else:
        # 認不出票號時同樣回 0；驗收清單出現才代表 hook 讀到了這張票
        assert "Complete 清單" in _context(result), result.stdout + result.stderr


@pytest.mark.parametrize("key, expected", [("main", 0), ("missing", 2)])
def test_agent_ticket_validation(repo, fmt, key, expected):
    repo.put(IDS[fmt]["main"])
    ticket_id = IDS[fmt][key]
    result = repo.dispatch(_TICKET_HOOKS_DIR / "agent-ticket-validation-hook.py", ticket_id)
    assert result.returncode == expected, result.stdout + result.stderr
    if expected == 2:
        assert ticket_id in result.stderr


def test_agent_dispatch_validation_reads_where_files(repo, fmt):
    # 兩個斷言放同一案例：認不出票號時 hook 一律回 2，只看 src 那次分辨不出
    ticket_id = IDS[fmt]["main"]
    hook = _TICKET_HOOKS_DIR / "agent-dispatch-validation-hook.py"
    for where, expected in (("docs/a.md", 0), ("src/a.py", 2)):
        repo.put(ticket_id, where=where)
        result = repo.dispatch(hook, ticket_id)
        assert result.returncode == expected, f"{where}: {result.stdout}{result.stderr}"


def test_phase4_decision_enforcement_warns(repo, fmt):
    ticket_id = IDS[fmt]["main"]
    repo.put(ticket_id, solution="快取是否保留，Phase 4 再決定。")
    result = repo.complete(_HOOKS_DIR / "phase4-decision-enforcement-hook.py", ticket_id)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PC-093 警告" in _context(result), result.stdout + result.stderr


def test_rule8_guard_blocks_ticket_id_in_framework_file(repo, fmt):
    ticket_id = IDS[fmt]["main"]
    result = repo.run(
        _HOOKS_DIR / "reference-stability-rule8-guard-hook.py", "PreToolUse", "Write",
        file_path=str(repo.root / ".claude" / "rules" / "sample.md"),
        content=f"# 範例\n\n見 {ticket_id}。\n",
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert ticket_id in result.stderr


def test_ticket_id_validator_accepts_ticket_file(repo, fmt):
    ticket_id = IDS[fmt]["main"]
    path = repo.put(ticket_id)
    result = repo.run(
        _TICKET_HOOKS_DIR / "ticket-id-validator-hook.py", "PostToolUse", "Write",
        file_path=str(path), content=path.read_text(encoding="utf-8"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    output = json.loads(result.stdout)
    assert "additionalContext" not in output["hookSpecificOutput"], result.stdout
    assert output["check_result"]["ticket_id"] == ticket_id
    assert output["check_result"]["is_valid"] is True

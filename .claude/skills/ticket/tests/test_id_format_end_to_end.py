"""新格式票號 `<標籤>-<流水號>` 的 CLI 端到端測試，逐案以舊格式票號對照。

一律在暫存 git repo 以子行程執行 ticket CLI；票檔直接寫入，不經 create。
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SKILL_ROOT = Path(__file__).resolve().parents[1]
VERSION, NEXT_VERSION = "4.0.0", "4.1.0"


def _new(tag: str, seq: str) -> str:
    # 由片段組裝，避免原始碼出現完整的新格式票號
    return "-".join([tag, seq])


def _old(version: str, seq: str) -> str:
    return "-".join([version, "W1", seq])


# 每個格式的四個角色：main 受測票、other 同系列的另一張、renamed 改號目標、
# foreign rename 必須拒絕的目標（新格式跨標籤、舊格式跨版本）
IDS = {
    "legacy": {
        "main": _old(VERSION, "001"), "other": _old(VERSION, "002"),
        "renamed": _old(VERSION, "009"), "foreign": _old(NEXT_VERSION, "001"),
    },
    "new": {
        "main": _new("K7M", "0001"), "other": _new("K7M", "0002"),
        "renamed": _new("K7M", "0009"), "foreign": _new("P2X", "0001"),
    },
}


@pytest.fixture(params=sorted(IDS))
def fmt(request) -> str:
    return request.param


def _env(tmp_path: Path, repo: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    for name in ("TICKET_SYSTEM_TEST_ISOLATION", "SKILL_CLI_CALLER_CWD"):
        env.pop(name, None)
    env.update(
        CLAUDE_PROJECT_DIR=str(repo),
        HOOK_LOGS_DIR=str(tmp_path / "hook-logs"),
        PYTHONPATH=str(SKILL_ROOT),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
    )
    return env


class Repo:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "repo"
        self.root.mkdir()
        self.env = _env(tmp_path, self.root)
        (self.root / "CLAUDE.md").write_text("# test\n", encoding="utf-8")
        (self.root / "docs").mkdir()
        (self.root / "docs" / "todolist.yaml").write_text(
            f"versions:\n- version: {VERSION}\n  status: active\n"
            f"- version: {NEXT_VERSION}\n  status: active\n",
            encoding="utf-8",
        )
        for version in (VERSION, NEXT_VERSION):
            self.tickets(version).mkdir(parents=True)
            (self.tickets(version) / ".gitkeep").touch()
        self.git("init", "-q", "-b", "main")
        self.commit()

    def tickets(self, version: str) -> Path:
        return self.root / "docs" / "work-logs" / "v4" / f"v{version[:3]}" / f"v{version}" / "tickets"

    def path(self, ticket_id: str, version: str = VERSION) -> Path:
        return self.tickets(version) / f"{ticket_id}.md"

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=str(self.root), env=self.env,
            capture_output=True, text=True, check=True,
        ).stdout

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "fixture")

    def put(self, ticket_id: str, status: str = "pending") -> None:
        started = "'2026-01-01T00:00:00'" if status == "in_progress" else None
        frontmatter = {
            "id": ticket_id, "title": "測試票", "type": "IMP", "status": status,
            "version": VERSION, "wave": 1, "priority": "P2", "parent_id": None,
            "children": [], "blockedBy": [], "relatedTo": [], "spawned_tickets": [],
            "source_ticket": None, "who": {"current": "thyme-python-developer"},
            "what": "寫一份文件", "when": "現在", "where": {"layer": "Application", "files": ["docs/a.md"]},
            "why": "測試", "how": {"task_type": "Implementation", "strategy": "寫入"},
            "acceptance": ["[x] 文件已寫入"], "assigned": True, "creation_accepted": True,
            "started_at": started, "completed_at": None,
            "created": "2026-01-01", "updated": "2026-01-01",
        }
        body = (
            "# Execution Log\n\n## Task Summary\n\n寫一份文件\n\n"
            "## Problem Analysis\n\n缺少該文件。\n\n## Solution\n\n已寫入 docs/a.md。\n\n"
            "Phase 4 審查豁免：純文件或設定：只寫一份文件\n審查者：thyme-python-developer\n\n"
            "### 自檢結果\n\n已核對 docs/a.md。\n\n"
            "## Test Results\n\nuv run pytest：1 passed。\n\n"
            "## Completion Info\n\n**Completion Time**: (pending)\n"
            "**Executing Agent**: thyme-python-developer\n**Review Status**: pending\n"
        )
        self.path(ticket_id).write_text(
            f"---\n{yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False)}---\n\n{body}",
            encoding="utf-8",
        )
        self.commit()

    def field(self, ticket_id: str, name: str, version: str = VERSION):
        return yaml.safe_load(self.path(ticket_id, version).read_text(encoding="utf-8").split("---\n")[1])[name]

    def subject(self) -> str:
        return self.git("log", "-1", "--format=%s").strip()

    def ticket(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "ticket_system.scripts.ticket", *args],
            cwd=str(self.root), env=self.env, capture_output=True, text=True, timeout=120,
        )


@pytest.fixture
def repo(tmp_path) -> Repo:
    return Repo(tmp_path)


def _ok(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_claim(repo, fmt):
    ticket_id = IDS[fmt]["main"]
    repo.put(ticket_id)
    _ok(repo.ticket("track", "claim", ticket_id))
    assert repo.field(ticket_id, "status") == "in_progress"
    assert repo.subject() == f"chore({ticket_id}): claim status"


def test_append_log(repo, fmt):
    ticket_id = IDS[fmt]["main"]
    repo.put(ticket_id, "in_progress")
    _ok(repo.ticket("track", "append-log", ticket_id, "--section", "Test Results", "追加一行紀錄"))
    assert "追加一行紀錄" in repo.path(ticket_id).read_text(encoding="utf-8")
    assert repo.subject().startswith(f"chore({ticket_id}): ")


def test_complete(repo, fmt):
    ticket_id = IDS[fmt]["main"]
    repo.put(ticket_id, "in_progress")
    _ok(repo.ticket("track", "complete", ticket_id, "--as", "thyme-python-developer"))
    assert repo.field(ticket_id, "status") == "completed"


def test_migrate(repo, fmt):
    ticket_id = IDS[fmt]["main"]
    repo.put(ticket_id)
    _ok(repo.ticket("migrate", ticket_id, NEXT_VERSION))
    assert not repo.path(ticket_id).exists()
    assert repo.path(ticket_id, NEXT_VERSION).is_file()
    assert repo.field(ticket_id, "id", NEXT_VERSION) == ticket_id
    assert repo.field(ticket_id, "version", NEXT_VERSION) == NEXT_VERSION


@pytest.mark.parametrize("command", ["runqueue", "list", "board", "summary"])
def test_query_commands_list_ticket(repo, fmt, command):
    ticket_id = IDS[fmt]["main"]
    repo.put(ticket_id)
    # board 的樹狀圖省略舊格式票號的版本前綴；新格式沒有前綴可省，列完整票號
    shown = ticket_id.removeprefix(f"{VERSION}-") if command == "board" else ticket_id
    assert shown in _ok(repo.ticket("track", command, "--version", VERSION))


def test_resolve(repo, fmt):
    ticket_id = IDS[fmt]["main"]
    repo.put(ticket_id)
    assert ticket_id in _ok(repo.ticket("track", "resolve", ticket_id))


def test_set_lineage_source_ticket(repo, fmt):
    ticket_id, source = IDS[fmt]["main"], IDS[fmt]["other"]
    repo.put(ticket_id)
    repo.put(source)
    _ok(repo.ticket("track", "set-lineage", ticket_id, "--source-ticket", source))
    assert repo.field(ticket_id, "source_ticket") == source


def test_close_superseded_by(repo, fmt):
    ticket_id, successor = IDS[fmt]["main"], IDS[fmt]["other"]
    repo.put(ticket_id)
    repo.put(successor)
    _ok(repo.ticket("track", "close", ticket_id, "--reason", "superseded_by", "--resolved-by", successor))
    assert repo.field(ticket_id, "status") == "closed"
    assert successor in repo.path(ticket_id).read_text(encoding="utf-8")


def test_rename_within_series(repo, fmt):
    ticket_id, renamed = IDS[fmt]["main"], IDS[fmt]["renamed"]
    repo.put(ticket_id)
    _ok(repo.ticket("track", "rename", ticket_id, renamed))
    assert not repo.path(ticket_id).exists()
    assert repo.field(renamed, "id") == renamed


# 拒絕原因：舊格式是跨版本，新格式是跨標籤
REJECT_REASON = {"legacy": "版本", "new": "標籤"}


def test_rename_across_series_rejected(repo, fmt):
    ticket_id, foreign = IDS[fmt]["main"], IDS[fmt]["foreign"]
    repo.put(ticket_id)
    result = repo.ticket("track", "rename", ticket_id, foreign)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert REJECT_REASON[fmt] in output and "相同" in output, output
    assert repo.path(ticket_id).is_file()

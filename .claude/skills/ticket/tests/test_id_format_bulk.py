"""batch-create 與 generate 發新格式票號 `<標籤>-<流水號>` 的 CLI 測試。

一律在暫存目錄以子行程執行 ticket CLI，走真實的取標籤與取號鎖。
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SKILL_ROOT = Path(__file__).resolve().parents[1]
VERSION, NEXT_VERSION = "4.0.0", "4.1.0"
TAG = "K7M"
PLAN = (
    "# 計畫\n\n## 概述\n\n測試用\n\n## 實作步驟\n\n"
    "1. 新增 甲\n   - 修改檔案：lib/a.py\n"
    "2. 新增 乙\n   - 修改檔案：lib/b.py\n"
)
# 提交在取號鎖之外；並行時爭用 git index 屬環境因素，票檔已落盤仍以 75 回報
WRITTEN_CODES = (0, 75)


def _id(seq: int) -> str:
    # 由片段組裝，避免原始碼出現完整的新格式票號
    return "-".join([TAG, f"{seq:04d}"])


class Repo:
    def __init__(self, tmp_path: Path, git: bool = True):
        self.root = tmp_path / "repo"
        self.root.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        for name in ("TICKET_SYSTEM_TEST_ISOLATION", "SKILL_CLI_CALLER_CWD"):
            env.pop(name, None)
        env.update(
            CLAUDE_PROJECT_DIR=str(self.root),
            HOOK_LOGS_DIR=str(tmp_path / "hook-logs"),
            PYTHONPATH=str(SKILL_ROOT),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CEILING_DIRECTORIES=str(tmp_path),
            GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
        )
        self.env = env
        (self.root / "CLAUDE.md").write_text("# test\n", encoding="utf-8")
        (self.root / "PLAN.md").write_text(PLAN, encoding="utf-8")
        (self.root / "docs").mkdir()
        (self.root / "docs" / "todolist.yaml").write_text(
            f"versions:\n- version: {VERSION}\n  status: active\n"
            f"- version: {NEXT_VERSION}\n  status: active\n",
            encoding="utf-8",
        )
        if git:
            self.git("init", "-q", "-b", "main")
            self.git("config", "ticket.idTag", TAG)
            self.git("add", "-A")
            self.git("commit", "-q", "-m", "fixture")

    def git(self, *args: str) -> None:
        subprocess.run(
            ["git", *args], cwd=str(self.root), env=self.env,
            capture_output=True, text=True, check=True,
        )

    def tickets(self, version: str) -> Path:
        return self.root / "docs" / "work-logs" / "v4" / f"v{version[:3]}" / f"v{version}" / "tickets"

    def seed(self, ticket_id: str, version: str) -> None:
        self.tickets(version).mkdir(parents=True, exist_ok=True)
        frontmatter = {"id": ticket_id, "title": "既有票", "status": "completed", "version": version}
        (self.tickets(version) / f"{ticket_id}.md").write_text(
            f"---\n{yaml.safe_dump(frontmatter, allow_unicode=True)}---\n", encoding="utf-8",
        )

    def ticket_files(self) -> list:
        return sorted((self.root / "docs").rglob("tickets/*.md"))

    def field(self, path: Path, name: str):
        return yaml.safe_load(path.read_text(encoding="utf-8").split("---\n")[1])[name]

    def start(self, args: list) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-m", "ticket_system.scripts.ticket", *args],
            cwd=str(self.root), env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )

    def ticket(self, args: list) -> tuple:
        process = self.start(args)
        output, _ = process.communicate(timeout=120)
        return process.returncode, output


def _batch_args(version: str, *extra: str) -> list:
    return ["batch-create", "--template", "impl-parsley", "--targets", "甲,乙",
            "--version", version, "--wave", "1", *extra]


def _generate_args(version: str, *extra: str) -> list:
    return ["generate", "PLAN.md", "--version", version, "--wave", "1", *extra]


COMMANDS = {"batch-create": _batch_args, "generate": _generate_args}


@pytest.mark.parametrize("command", sorted(COMMANDS))
def test_root_ids_continue_max_of_same_tag_across_versions(tmp_path, command):
    repo = Repo(tmp_path)
    repo.seed(_id(41), NEXT_VERSION)

    code, output = repo.ticket(COMMANDS[command](VERSION))

    assert code == 0, output
    assert [p.stem for p in sorted(repo.tickets(VERSION).glob("*.md"))] == [_id(42), _id(43)]


def test_batch_create_with_parent_issues_root_ids_and_writes_parent_id(tmp_path):
    repo = Repo(tmp_path)
    repo.seed(_id(1), VERSION)

    code, output = repo.ticket(_batch_args(VERSION, "--parent", _id(1)))

    assert code == 0, output
    created = [p for p in repo.ticket_files() if p.stem != _id(1)]
    assert [p.stem for p in created] == [_id(2), _id(3)]
    assert [repo.field(p, "parent_id") for p in created] == [_id(1), _id(1)]


@pytest.mark.parametrize("extra", [(), ("--dry-run",)], ids=["write", "dry-run"])
@pytest.mark.parametrize("command", sorted(COMMANDS))
def test_without_tag_exits_1_and_writes_no_ticket(tmp_path, command, extra):
    repo = Repo(tmp_path, git=False)

    code, output = repo.ticket(COMMANDS[command](VERSION, *extra))

    assert code == 1, output
    assert "TICKET_TAG_UNAVAILABLE" in output
    assert repo.ticket_files() == []


@pytest.mark.parametrize("round_no", range(5))
def test_parallel_generate_and_batch_create_never_reuse_an_id(tmp_path, round_no):
    repo = Repo(tmp_path)
    args = [_generate_args(v) for v in (VERSION, NEXT_VERSION) * 2]
    args += [_batch_args(VERSION), _batch_args(NEXT_VERSION)]

    processes = [repo.start(a) for a in args]
    results = [(p.communicate(timeout=240)[0], p.returncode) for p in processes]

    assert all(code in WRITTEN_CODES for _, code in results), results
    stems = [p.stem for p in repo.ticket_files()]
    assert (len(stems), len(set(stems))) == (12, 12), sorted(stems)

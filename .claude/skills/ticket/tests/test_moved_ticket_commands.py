"""已搬到其他版本目錄的票，各命令以票號就能找到（4.0.0-W1-1056）。

fixture 在 tmp git repo 放跨版本的票：3.9.0-W1-011 與 K7M-0043 住在 4.1.0。
"""
from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import pytest
import yaml

from ticket_system.commands import track_batch
from ticket_system.commands.track_set_lineage import execute_set_lineage
from ticket_system.lib import close_resolution_check, git_utils, parser
from ticket_system.lib.paths import get_tickets_dir
from ticket_system.lib.ticket_loader import list_tickets, load_ticket
from ticket_system.lib.worklog_appender import _build_worklog_path

BATCH = "4.0.0"
HOME = "4.1.0"
LOCAL_ID = "4.0.0-W1-001"
OLD_ID = "3.9.0-W1-011"
NEW_ID = "K7M-0043"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True
    ).stdout


def _write(directory: str, tid: str, **extra) -> Path:
    fm = {
        "id": tid, "title": f"票 {tid}", "type": "IMP", "status": "pending",
        "version": directory, "wave": 1, "priority": "P2", "what": "w",
        "children": [], "acceptance": ["[x] a"],
    }
    fm.update(extra)
    path = get_tickets_dir(directory) / f"{tid}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n" + yaml.dump(fm, allow_unicode=True, sort_keys=False) + "---\n\n"
        "# Execution Log\n\n## Solution\n\n### 自檢結果\n\n- [x] 已自檢\n\n"
        "Phase 4 審查豁免：單行修正且無邏輯分支：測試 fixture\n\n"
        "## Test Results\n\npytest passed\n",
        encoding="utf-8",
    )
    return path


def _worklog(version: str) -> Path:
    path = _build_worklog_path(version)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"# {version}\n\n## 開發日誌\n\n### 2026-01-01\n\n- 起始\n", encoding="utf-8"
    )
    return path


def _fm(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(git_utils, "_COMMIT_RETRY_BUDGET_SECONDS", 0.0)
    parser._ticket_cache.clear()
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / ".gitignore").write_text("*.lock\n.claude/\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def leases(monkeypatch) -> list:
    calls: list = []
    for name in ("claim_lease", "release_lease"):
        monkeypatch.setattr(track_batch, name, lambda v, tid: calls.append((v, tid)))
    return calls


def _seed(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed")


def test_set_lineage_accepts_moved_source_ticket(repo):
    path = _write(BATCH, LOCAL_ID)
    _write(HOME, OLD_ID)
    _seed(repo)
    args = argparse.Namespace(
        ticket_id=LOCAL_ID, version=BATCH,
        source_ticket=OLD_ID, clear_source_ticket=False,
        discovered_during=None, clear_discovered_during=False,
        dispatch_reason=None, clear_dispatch_reason=False,
    )
    assert execute_set_lineage(args, BATCH) == 0
    assert _fm(path)["source_ticket"] == OLD_ID


def test_batch_claim_across_versions(repo, leases):
    paths = [_write(BATCH, LOCAL_ID), _write(HOME, OLD_ID), _write(HOME, NEW_ID)]
    _seed(repo)
    args = argparse.Namespace(ticket_ids=",".join([LOCAL_ID, OLD_ID, NEW_ID]))
    assert track_batch.execute_batch_claim(args, BATCH) == 0
    assert [_fm(p)["status"] for p in paths] == ["in_progress"] * 3
    assert leases == [(BATCH, LOCAL_ID), (HOME, OLD_ID), (HOME, NEW_ID)]


@pytest.mark.parametrize(
    "second_version", [HOME, f"v{HOME}"], ids=["same", "v-prefix"]
)
def test_batch_complete_writes_own_version_worklogs_in_one_commit(
    repo, leases, second_version
):
    paths = [
        _write(BATCH, LOCAL_ID, status="in_progress"),
        _write(HOME, OLD_ID, status="in_progress"),
        _write(HOME, NEW_ID, status="in_progress", version=second_version),
    ]
    logs = {v: _worklog(v) for v in (BATCH, HOME)}
    _seed(repo)
    args = argparse.Namespace(
        ticket_ids=",".join([LOCAL_ID, OLD_ID, NEW_ID]), dry_run=False
    )

    assert track_batch.execute_batch_complete(args, BATCH) == 0

    assert [_fm(p)["status"] for p in paths] == ["completed"] * 3
    assert leases == [(BATCH, LOCAL_ID), (HOME, OLD_ID), (HOME, NEW_ID)]
    assert _git(repo, "rev-list", "--count", "HEAD").strip() == "2"
    committed = {
        v: _git(repo, "show", f"HEAD:{p.relative_to(repo).as_posix()}")
        for v, p in logs.items()
    }
    assert f"{LOCAL_ID} 完成" in committed[BATCH]
    assert OLD_ID not in committed[BATCH] and NEW_ID not in committed[BATCH]
    assert f"{OLD_ID} 完成" in committed[HOME]
    assert f"{NEW_ID} 完成" in committed[HOME]


def test_list_skips_attachment_of_moved_ticket(repo):
    _write(BATCH, LOCAL_ID)
    _write(HOME, OLD_ID)
    attachment = get_tickets_dir(BATCH) / f"{OLD_ID}-phase1-design.md"
    attachment.write_text("# 設計附件\n", encoding="utf-8")
    assert [t["id"] for t in list_tickets(BATCH)] == [LOCAL_ID]


def test_closed_by_rejects_broken_moved_file_of_other_ticket(repo, capsys):
    path = get_tickets_dir(HOME) / f"{OLD_ID}.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        f"---\nid: 3.9.0-W1-999\nversion: {HOME}\nbad: [\n---\n", encoding="utf-8"
    )
    assert close_resolution_check._ticket_exists(OLD_ID, load_ticket) is False
    assert OLD_ID in capsys.readouterr().err

"""audit、board、snapshot 對沒有版本與波次的新格式票號算出正確的根票與波次。

fixture 在 tmp git repo 建票，命令一律經 CLI 入口對 tmp repo 執行。
新格式票號由片段組裝，避免原始碼內出現完整實例。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from ticket_system.lib import parser
from ticket_system.lib.acceptance_auditor import (
    _extract_root_ticket_id,
    _has_followup_in_chain,
)
from ticket_system.lib.paths import get_tickets_dir

VER = "4.0.0"
NEW_ROOT = "-".join(("K7M", "0042"))
NEW_W2 = "-".join(("K7M", "0050"))
OLD_ROOT = "-".join((VER, "W1", "052"))
OLD_W2 = "-".join((VER, "W2", "001"))
FOLLOWUP_ROW = "| 後續任務銜接檢查 | {} |"


def _write(tid: str, wave: int | None = 1, **extra) -> None:
    fm = {
        "id": tid, "title": f"票 {tid}", "type": "IMP", "status": "pending",
        "version": VER, "wave": wave, "priority": "P2", "what": "w",
        "when": "n", "why": "y", "children": [], "blockedBy": [],
        "relatedTo": [], "spawned_tickets": [], "source_ticket": None,
        "acceptance": ["[ ] a1"], "assigned": False,
    }
    fm.update(extra)
    path = get_tickets_dir(VER) / f"{tid}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    dumped = yaml.dump(fm, allow_unicode=True, sort_keys=False, width=1000)
    path.write_text(f"---\n{dumped}---\n\n# Execution Log\n", encoding="utf-8")


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("TICKET_SYSTEM_TEST_ISOLATION", "1")
    monkeypatch.chdir(tmp_path)
    parser._ticket_cache.clear()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "todolist.yaml").write_text(
        yaml.dump({"versions": [{"version": VER, "status": "active"}]}),
        encoding="utf-8")
    return tmp_path


@pytest.fixture
def run(repo, monkeypatch, capsys):
    """經 CLI 入口執行 `ticket track <argv>`，回傳標準輸出。"""
    from ticket_system.scripts import ticket as cli

    def _run(*argv: str) -> str:
        monkeypatch.setattr(sys, "argv", ["ticket", "track", *argv])
        try:
            cli.main()
        except SystemExit:
            pass  # audit 對未完成的票回非 0；案例只比對輸出
        return capsys.readouterr().out

    return _run


# --- 根票與同鏈後續票 ---------------------------------------------------------


@pytest.mark.parametrize("tid, root", [
    (NEW_ROOT, NEW_ROOT),
    (f"{NEW_ROOT}.1", NEW_ROOT),
    (f"{NEW_ROOT}.1.2", NEW_ROOT),
    (OLD_ROOT, OLD_ROOT),
    (f"{OLD_ROOT}.4.1", OLD_ROOT),
    ("bad", "bad"),
])
def test_root_ticket_id(tid, root):
    assert _extract_root_ticket_id(tid) == root


@pytest.mark.parametrize("root", [NEW_ROOT, OLD_ROOT], ids=["new", "old"])
@pytest.mark.parametrize("current, other, expected", [
    (".1", ".2", True),
    (".2", ".1", False),
    (".1.1", ".1.2", True),
    (".1", ".1.1", True),
    ("", ".1", True),
], ids=["larger", "smaller", "nested-larger", "descendant", "root-with-child"])
def test_followup_in_chain(repo, root, current, other, expected):
    for suffix in (current, other):
        _write(root + suffix)
    assert _has_followup_in_chain(root + current, VER) is expected


@pytest.mark.parametrize("root", [NEW_ROOT, OLD_ROOT], ids=["new", "old"])
def test_audit_reports_followup_by_sequence(run, root):
    for suffix in (".1", ".2"):
        _write(root + suffix, type="ANA")
    assert FOLLOWUP_ROW.format("FAIL") in run("audit", f"{root}.2", "--version", VER)
    assert FOLLOWUP_ROW.format("PASS") in run("audit", f"{root}.1", "--version", VER)


# --- 波次 --------------------------------------------------------------------


@pytest.fixture
def waves(repo) -> None:
    for tid in (NEW_ROOT, f"{NEW_ROOT}.1", OLD_ROOT):
        _write(tid, wave=1)
    for tid in (NEW_W2, OLD_W2):
        _write(tid, wave=2)


def test_board_wave_filter_lists_new_format(waves, run):
    out = run("board", "--version", VER, "--wave", "W1")
    assert "W1 (3 tasks)" in out, out
    assert NEW_ROOT in out, out
    assert NEW_W2 not in out, out
    assert "W2 (" not in out, out


def test_board_without_filter_lists_every_wave(waves, run):
    out = run("board", "--version", VER)
    assert "W1 (3 tasks)" in out, out
    assert "W2 (2 tasks)" in out, out


def test_snapshot_pending_summary_counts_by_wave(waves, run):
    out = run("snapshot")
    assert f"v{VER}: W1: 3 | W2: 2\n" in out, out


def test_snapshot_shows_question_mark_without_wave(repo, run):
    _write(NEW_ROOT, wave=None)
    out = run("snapshot")
    assert f"v{VER}: ?: 1\n" in out, out

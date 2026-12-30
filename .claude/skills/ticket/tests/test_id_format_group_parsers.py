"""以群組解析票號的 CLI 接受沒有版本與波次的新格式票號。

fixture 在 tmp git repo 建票，命令一律經 CLI 入口對 tmp repo 執行。
新格式票號由片段組裝，避免原始碼內出現完整實例。

audit-version --fix 只要有發現就回結束碼 1（修復成功亦同），
因此刪檔案例一律斷言檔案是否還在，不只看結束碼。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from ticket_system.lib import git_ops, git_utils, parser
from ticket_system.lib.id_parser import (
    calculate_chain_info,
    extract_core_ticket_id,
    extract_id_components,
)
from ticket_system.lib.paths import get_tickets_dir

VER = "4.0.0"
OTHER = "4.1.0"


def _new(number: str, label: str = "K7M") -> str:
    return "-".join((label, number))


def _old(number: str, version: str = VER, wave: str = "W1") -> str:
    return "-".join((version, wave, number))


ROOT = _new("0042")
CHILD = f"{ROOT}.1"
SECOND = _new("0043")
MISSING = _new("0077")
OLD_ROOT = _old("001")
OLD_SECOND = _old("002")
UNDECIDABLE = "無法由票號判定保留哪一份"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True
    ).stdout


def _path(version: str, stem: str) -> Path:
    return get_tickets_dir(version) / f"{stem}.md"


def _write(version: str, tid: str, **extra) -> Path:
    fm = {
        "id": tid, "title": f"票 {tid}", "type": "IMP", "status": "pending",
        "version": version, "wave": 1, "priority": "P2", "what": "w",
        "when": "n", "why": "y", "children": [], "blockedBy": [],
        "relatedTo": [], "spawned_tickets": [], "source_ticket": None,
        "acceptance": ["[ ] a1"], "assigned": False,
    }
    fm.update(extra)
    path = _path(version, tid)
    path.parent.mkdir(parents=True, exist_ok=True)
    dumped = yaml.dump(fm, allow_unicode=True, sort_keys=False, width=1000)
    path.write_text(f"---\n{dumped}---\n\n# Execution Log\n", encoding="utf-8")
    return path


def _fm(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("TICKET_SYSTEM_TEST_ISOLATION", "1")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(git_utils, "_COMMIT_RETRY_BUDGET_SECONDS", 0.0)
    monkeypatch.setattr(git_utils, "_sleep", lambda _s: None)
    monkeypatch.setattr(git_ops.time, "sleep", lambda _s: None)
    parser._ticket_cache.clear()
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "todolist.yaml").write_text(
        yaml.dump({"versions": [{"version": VER, "status": "active"},
                                {"version": OTHER, "status": "planned"}]}),
        encoding="utf-8")
    (tmp_path / ".gitignore").write_text("*.lock\n.claude/\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def run(repo, monkeypatch):
    """先把工作區入庫，再經 CLI 入口執行 `ticket track <argv>`。"""
    from ticket_system.scripts import ticket as cli

    def _run(*argv: str) -> int:
        if _git(repo, "status", "--porcelain").strip():
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "-m", "seed")
        monkeypatch.setattr(sys, "argv", ["ticket", "track", *argv])
        try:
            return cli.main() or 0
        except SystemExit as exc:
            return int(exc.code or 0)

    return _run


@pytest.fixture
def family(repo) -> None:
    """新舊格式各兩張根票，新格式另有一張子票。"""
    _write(VER, ROOT, children=[CHILD])
    _write(VER, CHILD, parent_id=ROOT)
    for tid in (SECOND, OLD_ROOT, OLD_SECOND):
        _write(VER, tid)


# --- id_parser ---------------------------------------------------------------


@pytest.mark.parametrize("raw, expected", [
    (ROOT, ROOT),
    (f"{CHILD}-phase1-design", CHILD),
    (f"{OLD_ROOT}.2-design", f"{OLD_ROOT}.2"),
])
def test_core_id_drops_only_the_suffix(raw, expected):
    assert extract_core_ticket_id(raw) == expected


def test_components_of_new_format_have_no_version_or_wave():
    assert extract_id_components(CHILD) == {
        "version": "", "wave": None, "sequence": "0042.1"}
    assert extract_id_components(OLD_ROOT) == {
        "version": VER, "wave": 1, "sequence": "001"}


@pytest.mark.parametrize("tid, root, parent, sequence", [
    (ROOT, ROOT, None, [42]),
    (f"{CHILD}.2", ROOT, CHILD, [42, 1, 2]),
    (f"{OLD_ROOT}.1.2", OLD_ROOT, f"{OLD_ROOT}.1", [1, 1, 2]),
])
def test_chain_info_keeps_label(tid, root, parent, sequence):
    assert calculate_chain_info(tid) == {
        "root": root, "parent": parent,
        "depth": len(sequence) - 1, "sequence": sequence}


# --- 列出 --------------------------------------------------------------------


@pytest.mark.parametrize("command", ["list", "runqueue", "board"])
def test_listing_commands_show_new_format(family, run, capsys, command):
    assert run(command, "--version", VER) == 0
    out = capsys.readouterr().out
    for tid in (ROOT, CHILD, OLD_ROOT):
        assert tid in out, out


def test_summary_counts_new_format(family, run, capsys):
    assert run("summary", "--version", VER) == 0
    out = capsys.readouterr().out
    for tid in (ROOT, CHILD, OLD_ROOT):
        assert tid in out, out


# --- set-lineage、close -------------------------------------------------------


@pytest.mark.parametrize("target", [ROOT, OLD_SECOND], ids=["new", "old"])
def test_set_lineage_accepts_both_formats(family, run, target):
    assert run("set-lineage", OLD_ROOT, "--source-ticket", target) == 0
    assert _fm(_path(VER, OLD_ROOT))["source_ticket"] == target


def test_set_lineage_rejects_missing_new_format(family, run, capsys):
    assert run("set-lineage", OLD_ROOT, "--source-ticket", MISSING) == 1
    assert f"不存在：{MISSING}" in capsys.readouterr().out
    assert _fm(_path(VER, OLD_ROOT))["source_ticket"] is None


@pytest.mark.parametrize("closing, target", [
    (ROOT, SECOND), (OLD_ROOT, SECOND), (OLD_ROOT, OLD_SECOND),
], ids=["new-new", "old-new", "old-old"])
def test_close_accepts_both_formats(repo, run, closing, target):
    for tid in {closing, target}:
        _write(VER, tid)
    rc = run("close", closing, "--reason", "superseded_by", "--resolved-by", target)
    assert rc == 0
    fm = _fm(_path(VER, closing))
    assert (fm["status"], fm["closed_by"]) == ("closed", target)


def test_close_rejects_missing_new_format(family, run, capsys):
    rc = run("close", OLD_ROOT, "--reason", "superseded_by", "--resolved-by", MISSING)
    assert rc != 0
    assert f"不存在：{MISSING}" in "".join(capsys.readouterr())
    assert _fm(_path(VER, OLD_ROOT))["status"] == "pending"


# --- rename ------------------------------------------------------------------


def test_rename_within_label_moves_children(family, run, capsys):
    target = _new("0060")
    assert run("rename", ROOT, target) == 0, capsys.readouterr()
    assert not _path(VER, ROOT).exists() and not _path(VER, CHILD).exists()
    assert _fm(_path(VER, target))["children"] == [f"{target}.1"]
    assert _fm(_path(VER, f"{target}.1"))["parent_id"] == target


def test_rename_old_format_still_works(family, run, capsys):
    assert run("rename", OLD_ROOT, _old("060")) == 0, capsys.readouterr()
    assert _path(VER, _old("060")).exists() and not _path(VER, OLD_ROOT).exists()


@pytest.mark.parametrize("source, target, reason", [
    (ROOT, _new("0060", "P3X"), "標籤必須相同"),
    (ROOT, _old("060"), "標籤必須相同，且不能在新舊格式之間改號"),
    (OLD_ROOT, _new("0060"), "標籤必須相同，且不能在新舊格式之間改號"),
    (OLD_ROOT, _old("060", OTHER), "版本前綴與波次須相同"),
], ids=["cross-label", "new-to-old", "old-to-new", "old-cross-version"])
def test_rename_rejects_other_prefix(family, run, capsys, source, target, reason):
    before = _path(VER, source).read_bytes()
    assert run("rename", source, target) == 1
    assert reason in capsys.readouterr().out
    assert _path(VER, source).read_bytes() == before
    assert not _path(VER, target).exists()


# --- 不存在的新格式票號 ---------------------------------------------------------


def test_parallel_check_reports_missing_ticket(family, run, capsys):
    assert run("parallel-check", MISSING) != 0
    text = "".join(capsys.readouterr())
    assert MISSING in text and "TypeError" not in text


def test_verify_reports_missing_ticket(family, run, capsys):
    try:
        rc = run("verify", MISSING)
        text = ""
    except Exception as exc:  # 查無票時的例外種類不是本測試的對象，只看訊息
        rc, text = 1, f"{type(exc).__name__}: {exc}"
    text += "".join(capsys.readouterr())
    assert rc != 0
    assert "找不到 Ticket" in text and "TypeError" not in text


# --- audit-version --fix ------------------------------------------------------


@pytest.mark.parametrize("tid", [_new("0099"), _old("099", "3.9.0")],
                         ids=["new", "old-moved"])
def test_fix_keeps_both_copies_when_undecidable(repo, run, capsys, tid):
    copies = [_write(VER, tid), _write(OTHER, tid)]
    assert run("audit-version", "--fix") == 1
    out = capsys.readouterr().out
    assert [p.exists() for p in copies] == [True, True]
    assert f"[重複] {tid}" in out and UNDECIDABLE in out
    assert "多個 clone 同時建票" in out
    assert "刪除其他版本的副本" not in out


def test_fix_still_deletes_copy_outside_recommended_version(repo, run, capsys):
    keep, drop = _write(VER, OLD_ROOT), _write(OTHER, OLD_ROOT)
    run("audit-version", "--fix")
    assert keep.exists() and not drop.exists()
    assert UNDECIDABLE not in capsys.readouterr().out


def test_fix_keeps_moved_ticket_when_only_attachment_remains(repo, run, capsys):
    """建議版本目錄只剩附屬檔時，附屬檔不算一份票。"""
    moved = _write(OTHER, OLD_ROOT)
    attachment = _path(VER, f"{OLD_ROOT}-design")
    attachment.parent.mkdir(parents=True, exist_ok=True)
    attachment.write_text("# 設計\n", encoding="utf-8")
    assert run("audit-version", "--fix") == 1
    assert moved.exists() and attachment.exists()
    assert UNDECIDABLE in capsys.readouterr().out

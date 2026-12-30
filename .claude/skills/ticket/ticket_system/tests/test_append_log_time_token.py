"""append-log 的時刻佔位符 @now@ 由 CLI 代入執行當下的時間。

覆蓋：
1. 對照：含佔位符時代入並印出處數；不含時逐字寫入且不印該行
2. 相近字面、反引號內、code fence 內不代入
3. --replace 與 --content-file 走同一代入
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import pytest

from ticket_system.lib import git_utils, ticket_loader
from ticket_system.lib.parser import parse_frontmatter


TID = "0.0.0-W0-NT1"
NOTICE = "[append-log] 時刻佔位符 @now@"
STAMP = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}"
BODY = (
    "## Solution\n"
    "<!-- Schema[IMP/Solution]: 選填 -->\n\n"
    "既有內容 X\n\n"
    "---\n\n"
    "## Test Results\n"
)


@pytest.fixture
def tmp_ticket_dir(tmp_path: Path) -> Path:
    d = tmp_path / "tickets"
    d.mkdir()
    return d


@pytest.fixture
def patch_paths(tmp_ticket_dir: Path, monkeypatch):
    def _path(version: str, ticket_id: str) -> Path:
        return tmp_ticket_dir / f"{ticket_id}.md"

    def _load(version: str, ticket_id: str):
        path = tmp_ticket_dir / f"{ticket_id}.md"
        if not path.exists():
            return None
        fm, body = parse_frontmatter(path.read_text(encoding="utf-8"))
        if not fm:
            return None
        fm["_body"] = body
        fm["_path"] = str(path)
        return fm

    monkeypatch.setattr(ticket_loader, "get_ticket_path", _path)
    monkeypatch.setattr(ticket_loader, "load_ticket", _load)

    from ticket_system.commands import track_acceptance as ta_mod

    monkeypatch.setattr(ta_mod, "get_ticket_path", _path)
    monkeypatch.setattr(ta_mod, "load_ticket", _load)
    monkeypatch.setattr(git_utils, "commit_ticket_md_reporting", lambda *a, **k: False)


def _make_ticket(d: Path) -> Path:
    path = d / f"{TID}.md"
    fm = (
        "---\n"
        f"id: {TID}\n"
        "title: test\n"
        "type: IMP\n"
        "status: in_progress\n"
        "assigned: true\n"
        "tdd_phase: phase3b\n"
        "children: []\n"
        "blockedBy: []\n"
        "acceptance: []\n"
        "spawned_tickets: []\n"
        "---\n\n"
    )
    path.write_text(fm + BODY, encoding="utf-8")
    return path


def _call(content=None, content_file=None, replace=False) -> int:
    from ticket_system.commands.track_acceptance import execute_append_log

    ns = argparse.Namespace(
        ticket_id=TID,
        section="Solution",
        content=content,
        content_file=content_file,
        replace=replace,
    )
    return execute_append_log(ns, "0.0.0")


class TestSubstitution:
    def test_token_replaced_and_reported(self, tmp_ticket_dir, patch_paths, capsys):
        path = _make_ticket(tmp_ticket_dir)
        assert _call(content="### 收尾（@now@）") == 0
        text = path.read_text(encoding="utf-8")
        out = capsys.readouterr().out
        written = re.search(rf"### 收尾（({STAMP})）", text)
        assert written
        assert "@now@" not in text
        assert f"{NOTICE}：代入 1 處為 {written.group(1)}，保留 0 處" in out
        assert f"時間戳: {written.group(1)}" in out

    def test_without_token_verbatim_and_silent(
        self, tmp_ticket_dir, patch_paths, capsys
    ):
        path = _make_ticket(tmp_ticket_dir)
        assert _call(content="### 收尾（稍早）") == 0
        assert "### 收尾（稍早）" in path.read_text(encoding="utf-8")
        assert NOTICE not in capsys.readouterr().out

    @pytest.mark.parametrize(
        "payload",
        [
            "時刻 @now 結束",
            "時刻 @ now @ 結束",
            "時刻 @NOW@ 結束",
            "寫法是 `@now@` 佔位符",
            "指令 `echo @now@ done` 範例",
            "```text\n### 收尾（@now@）\n```",
        ],
    )
    def test_not_replaced(self, tmp_ticket_dir, patch_paths, payload):
        path = _make_ticket(tmp_ticket_dir)
        assert _call(content=payload) == 0
        assert payload in path.read_text(encoding="utf-8")

    def test_replaced_and_kept_counts(self, tmp_ticket_dir, patch_paths, capsys):
        _make_ticket(tmp_ticket_dir)
        assert _call(content="@now@ 與 `@now@`，再一次 @now@") == 0
        out = capsys.readouterr().out
        assert re.search(rf"代入 2 處為 {STAMP}，保留 1 處（在程式碼標記內）", out)

    def test_replace(self, tmp_ticket_dir, patch_paths):
        path = _make_ticket(tmp_ticket_dir)
        assert _call(content="覆寫於 @now@", replace=True) == 0
        text = path.read_text(encoding="utf-8")
        assert re.search(rf"覆寫於 {STAMP}", text)
        assert "既有內容 X" not in text

    def test_content_file(self, tmp_ticket_dir, patch_paths, tmp_path):
        path = _make_ticket(tmp_ticket_dir)
        source = tmp_path / "in.txt"
        source.write_text("### 自檔案（@now@）\n", encoding="utf-8")
        assert _call(content_file=str(source)) == 0
        assert re.search(rf"### 自檔案（{STAMP}）", path.read_text(encoding="utf-8"))

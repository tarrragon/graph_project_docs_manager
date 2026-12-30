"""error-pattern 上游狀態比對測試（3.6.0-W1-352.2）。

upstream_status 位於 .claude/skills/error-pattern/lib/upstream_status.py；
以 tmp_path 建本地與上游兩棵 error-patterns 樹。
"""

import os
import sys
from pathlib import Path

import pytest

_skill_lib = (
    Path(__file__).resolve().parent.parent.parent
    / "skills"
    / "error-pattern"
    / "lib"
)
if str(_skill_lib) not in sys.path:
    sys.path.insert(0, str(_skill_lib))

from upstream_status import classify, format_summary_lines  # noqa: E402


def _write(root, category, name, body="內容\n", issue=None):
    path = root / category / name
    path.parent.mkdir(parents=True, exist_ok=True)
    fm = f"---\nid: x\nupstream_issue: {issue}\n---\n" if issue else "---\nid: x\n---\n"
    path.write_text(fm + body, encoding="utf-8")
    return path


def _trees(tmp_path):
    local, upstream = tmp_path / "local", tmp_path / "upstream"
    local.mkdir()
    upstream.mkdir()
    return local, upstream


def test_installed_same_content_not_listed(tmp_path):
    local, upstream = _trees(tmp_path)
    _write(local, "process-compliance", "PC-ZZZ-001-a.md")
    _write(upstream, "process-compliance", "PC-ZZZ-001-a.md")
    status = classify(local, upstream)
    assert status.installed == 1
    assert not status.pending and not status.reported and not status.differing
    assert format_summary_lines(status) == []


def test_same_id_different_content_listed_separately(tmp_path):
    """E2 正向對照：同號不同內容必須落入 differing，不得被當成已收錄。"""
    local, upstream = _trees(tmp_path)
    _write(local, "process-compliance", "PC-ZZZ-002-a.md", body="本地版\n")
    _write(upstream, "process-compliance", "PC-ZZZ-002-b.md", body="上游版\n")
    status = classify(local, upstream)
    assert status.installed == 0
    assert [i for i, _ in status.differing] == ["PC-ZZZ-002"]
    assert not status.pending
    assert any("同號不同內容" in l and "PC-ZZZ-002" in l for l in format_summary_lines(status))


def test_reported_only_count_and_issue_numbers(tmp_path):
    local, upstream = _trees(tmp_path)
    _write(local, "implementation", "IMP-ZZZ-003-a.md", issue=77)
    _write(local, "implementation", "IMP-ZZZ-004-a.md", issue=78)
    status = classify(local, upstream)
    lines = format_summary_lines(status)
    assert len(lines) == 1
    assert "2" in lines[0] and "#77" in lines[0] and "#78" in lines[0]
    assert "IMP-ZZZ-003" not in lines[0]


def test_pending_listed_per_pattern_with_command(tmp_path):
    local, upstream = _trees(tmp_path)
    _write(local, "implementation", "IMP-ZZZ-005-a.md")
    _write(local, "implementation", "IMP-ZZZ-006-a.md")
    status = classify(local, upstream)
    text = "\n".join(format_summary_lines(status))
    assert "IMP-ZZZ-005" in text and "IMP-ZZZ-006" in text
    assert text.count("intake_draft.py") == 2
    assert ".claude/error-patterns/implementation/IMP-ZZZ-005-a.md" in text


def test_non_pattern_files_ignored(tmp_path):
    local, upstream = _trees(tmp_path)
    (local / "README.md").write_text("x", encoding="utf-8")
    (local / "_project-registry.yaml").write_text("x", encoding="utf-8")
    status = classify(local, upstream)
    assert not status.pending and status.installed == 0


def test_second_local_file_of_same_id_listed_as_pending(tmp_path):
    local, upstream = _trees(tmp_path)
    _write(local, "process-compliance", "PC-ZZZ-007-a.md")
    _write(local, "process-compliance", "PC-ZZZ-007-b.md", body="第二則\n")
    _write(upstream, "process-compliance", "PC-ZZZ-007-a.md")
    status = classify(local, upstream)
    text = "\n".join(format_summary_lines(status))
    assert status.installed == 1
    assert ".claude/error-patterns/process-compliance/PC-ZZZ-007-b.md" in text
    assert "intake_draft.py" in text


def test_two_identical_files_on_both_sides_both_installed(tmp_path):
    local, upstream = _trees(tmp_path)
    for root in (local, upstream):
        _write(root, "process-compliance", "PC-ZZZ-008-a.md", body="甲\n")
        _write(root, "process-compliance", "PC-ZZZ-008-b.md", body="乙\n")
    status = classify(local, upstream)
    assert status.installed == 2
    assert format_summary_lines(status) == []


def test_extra_local_file_after_upstream_paired_is_pending(tmp_path):
    local, upstream = _trees(tmp_path)
    _write(local, "process-compliance", "PC-ZZZ-009-a.md", body="本地甲\n")
    _write(local, "process-compliance", "PC-ZZZ-009-b.md", body="本地乙\n")
    _write(upstream, "process-compliance", "PC-ZZZ-009-b.md", body="上游\n")
    status = classify(local, upstream)
    assert [p.name for _, p in status.differing] == ["PC-ZZZ-009-b.md"]
    assert [p.name for _, p in status.pending] == ["PC-ZZZ-009-a.md"]


def test_unreadable_directory_reported_and_others_classified(tmp_path, monkeypatch, capsys):
    local, upstream = _trees(tmp_path)
    _write(local, "implementation", "IMP-ZZZ-010-a.md")
    blocked = _write(local, "process-compliance", "PC-ZZZ-011-a.md").parent
    real_scandir = os.scandir

    def fake_scandir(path="."):
        if Path(path) == blocked:
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", fake_scandir)
    status = classify(local, upstream)
    err = capsys.readouterr().err
    assert err == f"[upstream-status] 無法讀取 {blocked}：Permission denied\n"
    assert [i for i, _ in status.pending] == ["IMP-ZZZ-010"]


def _write_raw(root, name, content):
    path = root / "process-compliance" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


_LF = "---\nid: x\n---\n第一行\n第二行\n".encode("utf-8")
_CRLF = _LF.replace(b"\n", b"\r\n")


def test_crlf_local_same_content_as_lf_upstream_is_installed(tmp_path):
    local, upstream = _trees(tmp_path)
    _write_raw(local, "PC-ZZZ-012-a.md", _CRLF)
    _write_raw(upstream, "PC-ZZZ-012-a.md", _LF)
    status = classify(local, upstream)
    assert status.installed == 1
    assert format_summary_lines(status) == []


@pytest.mark.parametrize(
    "content",
    [
        _CRLF.replace("第二行".encode("utf-8"), "第三行".encode("utf-8")),
        _LF.replace("第二行".encode("utf-8"), "第三行".encode("utf-8")),
    ],
    ids=["one-char-and-newline", "one-char-only"],
)
def test_real_difference_stays_differing(tmp_path, content):
    local, upstream = _trees(tmp_path)
    _write_raw(local, "PC-ZZZ-013-a.md", content)
    _write_raw(upstream, "PC-ZZZ-013-a.md", _LF)
    status = classify(local, upstream)
    assert status.installed == 0
    assert [i for i, _ in status.differing] == ["PC-ZZZ-013"]


def test_multiple_crlf_files_of_same_id_paired_individually(tmp_path):
    local, upstream = _trees(tmp_path)
    for name, body in (("PC-ZZZ-014-a.md", "甲\n"), ("PC-ZZZ-014-b.md", "乙\n")):
        content = body.encode("utf-8")
        _write_raw(upstream, name, content)
        _write_raw(local, name, content.replace(b"\n", b"\r\n"))
    status = classify(local, upstream)
    assert status.installed == 2
    assert format_summary_lines(status) == []


def test_crlf_match_consumes_the_upstream_file(tmp_path):
    """命中的上游檔要移出配對清單，否則第二個本地檔會被誤列為 differing。"""
    local, upstream = _trees(tmp_path)
    _write_raw(local, "PC-ZZZ-015-a.md", _CRLF)
    _write_raw(local, "PC-ZZZ-015-z.md", "另一則\r\n".encode("utf-8"))
    _write_raw(upstream, "PC-ZZZ-015-a.md", _LF)
    status = classify(local, upstream)
    assert status.installed == 1
    assert not status.differing
    assert [p.name for _, p in status.pending] == ["PC-ZZZ-015-z.md"]


def test_binary_content_is_not_newline_converted(tmp_path):
    local, upstream = _trees(tmp_path)
    _write_raw(local, "PC-ZZZ-016-a.md", b"a\0b\r\n")
    _write_raw(upstream, "PC-ZZZ-016-a.md", b"a\0b\n")
    status = classify(local, upstream)
    assert status.installed == 0
    assert [i for i, _ in status.differing] == ["PC-ZZZ-016"]


def test_mixed_newlines_are_not_converted(tmp_path):
    local, upstream = _trees(tmp_path)
    _write_raw(local, "PC-ZZZ-017-a.md", b"a\r\nb\n")
    _write_raw(upstream, "PC-ZZZ-017-a.md", b"a\nb\n")
    status = classify(local, upstream)
    assert status.installed == 0
    assert [i for i, _ in status.differing] == ["PC-ZZZ-017"]

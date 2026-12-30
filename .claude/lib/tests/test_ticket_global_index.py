"""ticket ID 全域索引與單一版本取值（3.9.0-W1-001.1.1）。"""
import sys
from pathlib import Path

import pytest

from lib import hook_ticket
from lib.hook_ticket import (
    extract_version_from_ticket_id,
    find_ticket_file,
    find_ticket_path_in_index,
)

_TICKET_SKILL_DIR = Path(__file__).resolve().parents[2] / "skills" / "ticket"


def _write_ticket(root: Path, rel_dir: str, ticket_id: str, version: str) -> Path:
    d = root / "docs" / "work-logs" / rel_dir / "tickets"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{ticket_id}.md"
    p.write_text(f"---\nid: {ticket_id}\nversion: {version}\n---\n\nbody\n", encoding="utf-8")
    return p


def test_index_finds_ticket_moved_out_of_birth_version_dir(tmp_path):
    moved = _write_ticket(tmp_path, "v3/v3.10/v3.10.0", "3.9.0-W1-900", "3.10.0")
    assert find_ticket_path_in_index("3.9.0-W1-900", tmp_path) == moved
    assert find_ticket_file("3.9.0-W1-900", tmp_path) == moved


def test_extract_version_reads_version_field_not_id_prefix(tmp_path, monkeypatch):
    _write_ticket(tmp_path, "v3/v3.10/v3.10.0", "3.9.0-W1-901", "3.10.0")
    monkeypatch.setattr(hook_ticket, "get_shared_state_root", lambda: tmp_path)
    assert extract_version_from_ticket_id("3.9.0-W1-901") == "3.10.0"


def test_extract_version_falls_back_to_id_prefix_when_no_ticket(tmp_path, monkeypatch):
    monkeypatch.setattr(hook_ticket, "get_shared_state_root", lambda: tmp_path)
    assert extract_version_from_ticket_id("3.9.0-W1-999") == "3.9.0"
    assert extract_version_from_ticket_id("invalid") is None


def test_index_rebuilds_after_ticket_added(tmp_path):
    assert find_ticket_path_in_index("3.9.0-W1-902", tmp_path) is None
    p = _write_ticket(tmp_path, "v3/v3.10/v3.10.0", "3.9.0-W1-902", "3.10.0")
    assert find_ticket_path_in_index("3.9.0-W1-902", tmp_path) == p


def test_validator_reexports_single_definition():
    if str(_TICKET_SKILL_DIR) not in sys.path:
        sys.path.insert(0, str(_TICKET_SKILL_DIR))
    from ticket_system.lib import ticket_validator

    assert ticket_validator.extract_version_from_ticket_id is extract_version_from_ticket_id


# ---- 同票號多檔（4.0.0-W1-1057）----

_DIR_A = "v3/v3.10/v3.10.0"  # 路徑排序在 _DIR_B 之前
_DIR_B = "v3/v3.9/v3.9.0"
_NEW_ID = "K7Q-0001"


@pytest.fixture(params=[False, True], ids=["scan-asc", "scan-desc"])
def scan_order(request, monkeypatch):
    """固定 rglob 的回傳順序（正序與反序各跑一次）。"""
    original = Path.rglob
    monkeypatch.setattr(
        Path, "rglob",
        lambda self, pattern: iter(sorted(original(self, pattern), reverse=request.param)),
    )


@pytest.mark.parametrize("ticket_id", [_NEW_ID, "3.9.0-W1-910", "3.10.0-W1-910"])
@pytest.mark.parametrize("matching_dir, version", [(_DIR_A, "3.10.0"), (_DIR_B, "3.9.0")])
def test_duplicate_picks_file_whose_version_matches_dir(
    tmp_path, monkeypatch, scan_order, ticket_id, matching_dir, version
):
    monkeypatch.setattr(hook_ticket, "get_shared_state_root", lambda: tmp_path)
    paths = {d: _write_ticket(tmp_path, d, ticket_id, version) for d in (_DIR_A, _DIR_B)}
    assert find_ticket_path_in_index(ticket_id, tmp_path) == paths[matching_dir]
    assert find_ticket_file(ticket_id, tmp_path) == paths[matching_dir]


@pytest.mark.parametrize("version_a, version_b", [("v3.10.0", "3.9.0"), ("9.9.9", "9.9.9")],
                         ids=["both-match", "none-match"])
def test_duplicate_tie_picks_first_sorted_path(tmp_path, scan_order, version_a, version_b):
    first = _write_ticket(tmp_path, _DIR_A, _NEW_ID, version_a)
    _write_ticket(tmp_path, _DIR_B, _NEW_ID, version_b)
    assert find_ticket_path_in_index(_NEW_ID, tmp_path) == first


def test_duplicate_does_not_fall_back_to_id_prefix(tmp_path, scan_order):
    """version 欄位缺席時不以票號前綴當成相符。"""
    first = _write_ticket(tmp_path, _DIR_A, "3.9.0-W1-911", "9.9.9")
    _write_ticket(tmp_path, _DIR_B, "3.9.0-W1-911", "")
    assert find_ticket_path_in_index("3.9.0-W1-911", tmp_path) == first


def test_duplicate_warns_once_with_all_paths(tmp_path, capsys):
    _write_ticket(tmp_path, _DIR_A, _NEW_ID, "3.9.0")
    _write_ticket(tmp_path, _DIR_B, _NEW_ID, "3.9.0")
    find_ticket_path_in_index(_NEW_ID, tmp_path)
    rel_a, rel_b = (f"docs/work-logs/{d}/tickets/{_NEW_ID}.md" for d in (_DIR_A, _DIR_B))
    assert capsys.readouterr().err == (
        f"[hook_ticket] 票號 {_NEW_ID} 對應多個票檔，採用 {rel_b}；全部路徑：{rel_a}、{rel_b}\n"
    )
    find_ticket_path_in_index(_NEW_ID, tmp_path)
    assert capsys.readouterr().err == ""


def test_single_file_is_silent_even_if_other_id_is_duplicated(tmp_path, capsys):
    single = _write_ticket(tmp_path, _DIR_A, "K7Q-0002", "9.9.9")
    assert find_ticket_path_in_index("K7Q-0002", tmp_path) == single
    _write_ticket(tmp_path, _DIR_A, _NEW_ID, "3.10.0")
    _write_ticket(tmp_path, _DIR_B, _NEW_ID, "3.10.0")
    hook_ticket._TICKET_INDEX_CACHE.pop(tmp_path)
    assert find_ticket_path_in_index("K7Q-0002", tmp_path) == single
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("kind", ["not-utf8", "directory"])
def test_duplicate_unreadable_file_is_mismatch_with_reason(tmp_path, capsys, scan_order, kind):
    bad = _write_ticket(tmp_path, _DIR_A, _NEW_ID, "3.10.0")
    if kind == "not-utf8":
        bad.write_bytes(b"---\nversion: 3.10.0\n---\n\xff\n")
    else:
        bad.unlink()
        bad.mkdir()
    good = _write_ticket(tmp_path, _DIR_B, _NEW_ID, "3.9.0")
    assert find_ticket_path_in_index(_NEW_ID, tmp_path) == good
    reason_line, warning_line = capsys.readouterr().err.splitlines()
    assert reason_line.startswith(
        f"[hook_ticket] 讀取票檔失敗 docs/work-logs/{_DIR_A}/tickets/{_NEW_ID}.md: "
    )
    assert ("can't decode" if kind == "not-utf8" else "Is a directory") in reason_line
    assert "對應多個票檔" in warning_line
    find_ticket_path_in_index(_NEW_ID, tmp_path)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("content", ["version: 3.10.0\n", "---\nversion: [3.10.0\n---\n"],
                         ids=["no-frontmatter", "broken-yaml"])
def test_duplicate_unparsable_frontmatter_is_mismatch_without_reason(
    tmp_path, capsys, scan_order, content
):
    _write_ticket(tmp_path, _DIR_A, _NEW_ID, "3.10.0").write_text(content, encoding="utf-8")
    good = _write_ticket(tmp_path, _DIR_B, _NEW_ID, "3.9.0")
    assert find_ticket_path_in_index(_NEW_ID, tmp_path) == good
    assert "讀取票檔失敗" not in capsys.readouterr().err


def test_duplicate_returns_remaining_file_after_selected_is_deleted(tmp_path, monkeypatch):
    selected = _write_ticket(tmp_path, _DIR_A, _NEW_ID, "3.10.0")
    remaining = _write_ticket(tmp_path, _DIR_B, _NEW_ID, "3.10.0")
    assert find_ticket_path_in_index(_NEW_ID, tmp_path) == selected
    selected.unlink()
    assert find_ticket_path_in_index(_NEW_ID, tmp_path) == remaining

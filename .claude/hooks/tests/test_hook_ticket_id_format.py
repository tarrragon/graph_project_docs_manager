"""版本與波次以票檔 version、wave 欄位為準；舊格式票號只在欄位缺席時提供值。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from lib import hook_ticket
from lib.hook_ticket import (
    extract_version_from_ticket_id,
    extract_wave_from_ticket_id,
    find_ticket_file,
)

_TICKET_SKILL_DIR = Path(__file__).resolve().parents[2] / "skills" / "ticket"


def _new_id(seq: str) -> str:
    # 由片段組裝，避免原始碼出現完整的新格式票號
    return "-".join(["K7M", seq])


_PARENT = _new_id("0042")
_NEW_IDS = [_PARENT, _PARENT + ".1.2", _PARENT + "-phase1-design"]


@pytest.fixture(autouse=True)
def project_root(tmp_path, monkeypatch):
    monkeypatch.setattr(hook_ticket, "get_shared_state_root", lambda: tmp_path)
    hook_ticket._TICKET_INDEX_CACHE.clear()
    yield tmp_path
    hook_ticket._TICKET_INDEX_CACHE.clear()


def _write_ticket(root: Path, ticket_id: str, fields: str, version_dir: str = "4.1.0") -> Path:
    directory = root / "docs" / "work-logs" / f"v{version_dir}" / "tickets"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{ticket_id}.md"
    path.write_text(f"---\nid: {ticket_id}\n{fields}---\n\nbody\n", encoding="utf-8")
    return path


def _values(ticket_id: str):
    return extract_version_from_ticket_id(ticket_id), extract_wave_from_ticket_id(ticket_id)


@pytest.mark.parametrize("ticket_id", _NEW_IDS)
def test_new_format_reads_fields(project_root, ticket_id):
    path = _write_ticket(project_root, ticket_id, "version: 4.1.0\nwave: 3\n")
    assert _values(ticket_id) == ("4.1.0", 3)
    assert find_ticket_file(ticket_id, project_root) == path


def test_new_format_attachment_without_frontmatter_is_none(project_root):
    _write_ticket(project_root, _PARENT, "version: 4.1.0\nwave: 3\n")
    attachment = project_root / "docs/work-logs/v4.1.0/tickets" / f"{_PARENT}-notes.md"
    attachment.write_text("notes\n", encoding="utf-8")
    assert _values(_PARENT + "-notes") == (None, None)


def test_moved_legacy_ticket_uses_fields(project_root):
    _write_ticket(project_root, "3.9.0-W1-901", "version: 4.0.0\nwave: 2\n", "4.0.0")
    assert _values("3.9.0-W1-901") == ("4.0.0", 2)


@pytest.mark.parametrize("fields", ["", "wave:\n", "wave: abc\n", "wave: true\n"])
def test_unusable_fields_fall_back_to_legacy_id(project_root, fields):
    _write_ticket(project_root, "3.9.0-W7-902", fields)
    assert _values("3.9.0-W7-902") == ("3.9.0", 7)


@pytest.mark.parametrize("fields", ["", "wave: abc\n", "wave: true\n"])
def test_unusable_fields_give_none_for_new_format(project_root, fields):
    _write_ticket(project_root, _PARENT, fields)
    assert _values(_PARENT) == (None, None)


def test_missing_ticket_file(project_root):
    assert _values(_new_id("0099")) == (None, None)
    assert _values("3.9.0-W1-999") == ("3.9.0", 1)


@pytest.mark.parametrize(
    "ticket_id",
    ["", "invalid", "RFC-2119", "W1-001", _new_id("042"), "docs-W3-notes"],
)
def test_non_ticket_string_does_not_query_index(monkeypatch, ticket_id):
    def _fail(*args):
        raise AssertionError("索引不應被查詢")

    calls = []
    monkeypatch.setattr(
        hook_ticket, "find_ticket_path_in_index", lambda *args: calls.append(args) or _fail()
    )
    assert _values(ticket_id) == (None, None)
    assert calls == []


def test_validator_reexports_single_definitions():
    if str(_TICKET_SKILL_DIR) not in sys.path:
        sys.path.insert(0, str(_TICKET_SKILL_DIR))
    from ticket_system.lib import ticket_validator

    for name in (
        "extract_version_from_ticket_id",
        "extract_wave_from_ticket_id",
        "wave_from_frontmatter",
    ):
        assert getattr(ticket_validator, name) is getattr(hook_ticket, name)

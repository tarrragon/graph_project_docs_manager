"""依兄弟票與版本判斷的四支 hook：版本與波次取票檔欄位，新舊票號一致。"""

import importlib.util
import io
import json
import logging
import sys
from pathlib import Path

import pytest

_CLAUDE_DIR = Path(__file__).resolve().parents[2]
_HOOKS_DIR = _CLAUDE_DIR / "hooks"
for _path in (_HOOKS_DIR, _CLAUDE_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from acceptance_checkers import sibling_checker  # noqa: E402
from lib import hook_ticket  # noqa: E402

_LOGGER = logging.getLogger("test-id-format-sibling-hooks")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ownership = _load("id_format_file_ownership_guard", _HOOKS_DIR / "file-ownership-guard-hook.py")
claim_audit = _load("id_format_parallel_claim_audit", _HOOKS_DIR / "parallel-claim-audit-hook.py")
validator = _load(
    "id_format_ticket_id_validator",
    _CLAUDE_DIR / "skills" / "ticket" / "hooks" / "ticket-id-validator-hook.py",
)


def _new_id(seq: str) -> str:
    # 由片段組裝，避免原始碼出現完整的新格式票號
    return "-".join(["K7M", seq])


@pytest.fixture(autouse=True)
def project_root(tmp_path, monkeypatch):
    monkeypatch.setattr(hook_ticket, "get_shared_state_root", lambda: tmp_path)
    hook_ticket._TICKET_INDEX_CACHE.clear()
    yield tmp_path
    hook_ticket._TICKET_INDEX_CACHE.clear()


def _write(root, ticket_id, version="4.0.0", wave=1, status="in_progress",
           directory=None, files=("docs/a.md",)):
    """version 或 wave 為 None 時不寫該欄位；directory 省略時為 version。"""
    folder = root / "docs" / "work-logs" / f"v{directory or version}" / "tickets"
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"id: {ticket_id}", f"status: {status}"]
    if version is not None:
        lines.append(f"version: {version}")
    if wave is not None:
        lines.append(f"wave: {wave}")
    lines += ["where:", "  files:"] + [f"  - {name}" for name in files]
    path = folder / f"{ticket_id}.md"
    path.write_text("\n".join(lines + ["---", "", "body", ""]), encoding="utf-8")
    return path


def _count_calls(monkeypatch, module):
    original = module.extract_wave_from_ticket_id
    calls = []

    def counting(ticket_id):
        calls.append(ticket_id)
        return original(ticket_id)

    monkeypatch.setattr(module, "extract_wave_from_ticket_id", counting)
    return calls


# --- sibling_checker、parallel-claim-audit ---------------------------------

_TARGETS = [_new_id("0042"), "4.0.0-W1-001"]


def _write_mixed_wave(root, status):
    for ticket_id in _TARGETS + [_new_id("0043"), "3.9.0-W5-010"]:
        _write(root, ticket_id, status=status)
    _write(root, _new_id("0044"), wave=2, status=status)
    _write(root, "4.0.0-W1-002", wave=2, status=status)
    _write(root, _new_id("0045"), status="completed")


@pytest.mark.parametrize("target", _TARGETS)
def test_sibling_checker_lists_same_wave_and_reads_target_once(project_root, monkeypatch, target):
    _write_mixed_wave(project_root, "pending")
    calls = _count_calls(monkeypatch, sibling_checker)
    siblings = sibling_checker.find_pending_sibling_tickets(target, project_root, _LOGGER)
    expected = set(_TARGETS + [_new_id("0043"), "3.9.0-W5-010"]) - {target}
    assert set(siblings) == expected
    assert calls == [target]


def test_sibling_checker_skips_unreadable_ticket(project_root):
    _write_mixed_wave(project_root, "pending")
    broken = project_root / "docs/work-logs/v4.0.0/tickets" / f"{_new_id('0043')}.md"
    broken.write_bytes(b"---\nstatus: pending\nversion: 4.0.0\nwave: 1\n\xff\xfe\n---\n")
    siblings = sibling_checker.find_pending_sibling_tickets(_TARGETS[0], project_root, _LOGGER)
    assert set(siblings) == {"4.0.0-W1-001", "3.9.0-W5-010"}


@pytest.mark.parametrize("target", _TARGETS)
def test_claim_snapshot_lists_same_wave_and_reads_target_once(project_root, monkeypatch, target):
    _write_mixed_wave(project_root, "in_progress")
    calls = _count_calls(monkeypatch, claim_audit)
    wave, snapshot = claim_audit.build_same_wave_snapshot(target, project_root, _LOGGER)
    assert wave == 1
    assert {item["id"] for item in snapshot} == set(
        _TARGETS + [_new_id("0043"), "3.9.0-W5-010"]
    )
    assert calls == [target]


def test_claim_snapshot_skips_unreadable_ticket(project_root):
    _write_mixed_wave(project_root, "in_progress")
    broken = project_root / "docs/work-logs/v4.0.0/tickets" / f"{_new_id('0043')}.md"
    broken.write_bytes(b"---\nstatus: in_progress\nversion: 4.0.0\nwave: 1\n\xff\xfe\n---\n")
    _, snapshot = claim_audit.build_same_wave_snapshot(_TARGETS[0], project_root, _LOGGER)
    assert {item["id"] for item in snapshot} == set(_TARGETS + ["3.9.0-W5-010"])


# --- file-ownership-guard ---------------------------------------------------

def _conflicting_ids(root, target):
    return {
        conflict.conflicting_ticket_id
        for conflict in ownership.find_file_ownership_conflicts(target, root, _LOGGER)
    }


@pytest.mark.parametrize("target", [_new_id("0043"), "3.9.0-W1-011", "4.0.0-W1-002"])
def test_ownership_compares_version_field_not_prefix(project_root, target):
    _write(project_root, target, version="4.1.0", status="pending")
    same_version = {_new_id("0050"), "3.9.0-W1-051", "4.0.0-W1-052"}
    for ticket_id in same_version:
        _write(project_root, ticket_id, version="4.1.0")
    _write(project_root, _new_id("0053"), version="4.1.0", wave=2)
    _write(project_root, _new_id("0054"), version="4.1.0", status="pending")
    # 前綴與目標相同，但留在別的版本
    _write(project_root, "4.0.0-W1-050", version="4.0.0")
    _write(project_root, "3.9.0-W1-055", version="3.9.0")
    assert _conflicting_ids(project_root, target) == same_version


def test_ownership_falls_back_to_legacy_id_when_fields_missing(project_root):
    _write(project_root, _new_id("0043"), status="pending")
    _write(project_root, "4.0.0-W1-050", version=None, wave=None, directory="4.0.0")
    _write(project_root, _new_id("0051"), version=None, wave=None, directory="4.0.0")
    assert _conflicting_ids(project_root, _new_id("0043")) == {"4.0.0-W1-050"}


def test_ownership_skips_ticket_that_fails_to_parse(project_root, monkeypatch):
    target = _new_id("0043")
    _write(project_root, target, status="pending")
    _write(project_root, _new_id("0050"))
    broken = _write(project_root, _new_id("0051"))
    original = ownership.parse_ticket_frontmatter

    def parse(source, logger=None):
        if source == broken:
            raise OSError("unreadable")
        return original(source, logger)

    monkeypatch.setattr(ownership, "parse_ticket_frontmatter", parse)
    assert _conflicting_ids(project_root, target) == {_new_id("0050")}


def _raise(*_args, **_kwargs):
    raise RuntimeError("boom")


def test_ownership_unexpected_error_exits_zero(project_root, monkeypatch, capsys):
    monkeypatch.setattr(ownership, "get_shared_state_root", lambda *_: project_root)
    monkeypatch.setattr(ownership, "find_file_ownership_conflicts", _raise)
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Agent",
        "tool_input": {"prompt": f"Ticket: {_new_id('0043')}"},
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert ownership.main() == 0
    assert "boom" in capsys.readouterr().err


def test_claim_audit_unexpected_error_exits_zero(project_root, monkeypatch, capsys):
    monkeypatch.setattr(claim_audit, "is_claim_successful", lambda *_: True)
    monkeypatch.setattr(claim_audit, "build_same_wave_snapshot", _raise)
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": f"ticket track claim {_new_id('0043')}"},
        "tool_response": {"stdout": "", "stderr": ""},
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert claim_audit.main() == 0
    assert "boom" in capsys.readouterr().err


# --- ticket-id-validator ----------------------------------------------------

def _validate(path):
    return validator.validate_ticket_id(str(path), path.stem, _LOGGER)


@pytest.mark.parametrize(
    "ticket_id",
    [_new_id("0042"), _new_id("0042.1"), "3.9.0-W1-010", "4.0.0-W1-010"],
)
def test_validator_accepts_matching_version_field(project_root, ticket_id):
    assert _validate(_write(project_root, ticket_id)) == (True, "")


def test_validator_accepts_new_format_with_description_suffix(project_root):
    ticket_id = _new_id("0042")
    is_valid, message = _validate(_write(project_root, ticket_id + "-phase1-design"))
    assert is_valid
    assert f"核心 Ticket ID: {ticket_id}\n" in message


@pytest.mark.parametrize("ticket_id", [_new_id("0042"), "4.0.0-W1-010"])
def test_validator_warns_when_version_field_differs_from_directory(project_root, ticket_id):
    path = _write(project_root, ticket_id, version="4.1.0", directory="4.0.0")
    is_valid, message = _validate(path)
    assert not is_valid
    assert message.startswith("Ticket ID 版本與目錄版本不一致\n")
    assert "4.1.0" in message and "4.0.0" in message


@pytest.mark.parametrize("field", ["version", "wave"])
def test_validator_warns_when_new_format_lacks_field(project_root, field):
    path = _write(project_root, _new_id("0042"), directory="4.0.0", **{field: None})
    is_valid, message = _validate(path)
    assert not is_valid
    assert f"缺少 {field} 欄位" in message


def test_validator_falls_back_to_legacy_id_when_fields_missing(project_root):
    matching = _write(project_root, "4.0.0-W1-010", version=None, wave=None, directory="4.0.0")
    assert _validate(matching) == (True, "")
    moved = _write(project_root, "3.9.0-W1-020", version=None, directory="4.0.0")
    is_valid, message = _validate(moved)
    assert not is_valid
    assert message.startswith("Ticket ID 版本與目錄版本不一致\n")


def test_validator_checks_wave_range_from_field(project_root):
    path = _write(project_root, _new_id("0042"), wave=validator.WAVE_MAX + 1)
    is_valid, message = _validate(path)
    assert not is_valid
    assert "Wave 號不在合理範圍" in message


def test_validator_unexpected_error_exits_one(project_root, monkeypatch, capsys):
    path = _write(project_root, _new_id("0042"))
    monkeypatch.setattr(validator, "validate_ticket_id", _raise)
    payload = {"tool_name": "Write", "tool_input": {"file_path": str(path)}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert validator.main() == 1
    assert "boom" in capsys.readouterr().out

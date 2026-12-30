"""交接段落的票號比對接受新舊兩種格式（worklog_parser 與 Stop hook 副本）。

新格式票號由片段組裝，避免原始碼內出現完整實例。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ticket_system.lib.worklog_parser import extract_ticket_ids

HOOK_PATH = Path(__file__).parent.parent / "hooks" / "stop-worklog-handoff-sync-check-hook.py"
ACTIVE_VERSION = "0.18.0"

NEW_ID = "-".join(("K7M", "0042"))
NEW_CHILD_ID = NEW_ID + ".1"
MISSING_NEW_ID = "-".join(("K7M", "9999"))
OLD_ID = "-".join(("0.18.0", "W1", "1043"))
SHORT_ID = "-".join(("W1", "002"))
MOVED_ID = "-".join(("0.17.0", "W5", "001"))


def _load_hook():
    spec = importlib.util.spec_from_file_location("stop_handoff_sync_id_format", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def hook_mod(monkeypatch):
    module = _load_hook()
    monkeypatch.setattr(module, "_has_in_progress_ticket", lambda *a, **kw: False)
    monkeypatch.setattr(module, "_is_blocked_this_session", lambda *a, **kw: False)
    return module


def _make_project(tmp_path: Path, statuses: dict[str, str], worklog: str = "") -> Path:
    """票檔一律放在 active 版本目錄（MOVED_ID 因此與其票號版本不同）。"""
    root = tmp_path / "project"
    version_dir = root / "docs" / "work-logs" / "v0" / "v0.18" / "v0.18.0"
    (version_dir / "tickets").mkdir(parents=True)
    (root / "docs" / "todolist.yaml").write_text(
        f"versions:\n  - version: '{ACTIVE_VERSION}'\n    status: active\n", encoding="utf-8"
    )
    (version_dir / f"v{ACTIVE_VERSION}-main.md").write_text(worklog, encoding="utf-8")
    (root / ".claude" / "handoff" / "pending").mkdir(parents=True)
    for ticket_id, status in statuses.items():
        (version_dir / "tickets" / f"{ticket_id}.md").write_text(
            f"---\nid: {ticket_id}\nstatus: {status}\n---\n", encoding="utf-8"
        )
    return root


@pytest.mark.parametrize(
    "content, expected",
    [
        (
            f"先做 {NEW_CHILD_ID}，再做 {OLD_ID} 與 {SHORT_ID}",
            [NEW_CHILD_ID, OLD_ID, f"{ACTIVE_VERSION}-{SHORT_ID}"],
        ),
        # 舊格式沿用的 \b 樣式在緊鄰中文時取不到，故舊票號前留空白
        (f"接手{NEW_ID}與 {OLD_ID}，{NEW_ID}優先", [NEW_ID, OLD_ID]),
        ("RFC-2119、CVE-2024、K7M-042、0042、2026-12-29", []),
    ],
    ids=["mixed", "adjacent-and-duplicate", "lookalikes"],
)
def test_extract_ticket_ids_same_in_cli_and_hook(hook_mod, content, expected):
    assert extract_ticket_ids(content, ACTIVE_VERSION) == expected
    assert hook_mod._extract_ticket_ids(content, ACTIVE_VERSION) == expected


@pytest.mark.parametrize(
    "ticket_id, expected",
    [
        (OLD_ID, "completed"),
        (NEW_ID, "completed"),
        (MOVED_ID, "completed"),
        (MISSING_NEW_ID, None),
    ],
    ids=["old", "new", "moved-version", "missing"],
)
def test_status_found_by_ticket_id(tmp_path, hook_mod, ticket_id, expected):
    root = _make_project(tmp_path, {t: "completed" for t in (OLD_ID, NEW_ID, MOVED_ID)})

    assert hook_mod._load_ticket_status(root, ticket_id) == expected


@pytest.mark.parametrize("ticket_id", [OLD_ID, NEW_ID], ids=["old", "new"])
def test_drift_reported_only_for_open_ticket(tmp_path, hook_mod, ticket_id):
    worklog = f"## Handoff Context\n\n{ticket_id}\n"
    open_root = _make_project(tmp_path / "open", {ticket_id: "pending"}, worklog)
    done_root = _make_project(tmp_path / "done", {ticket_id: "completed"}, worklog)

    result = hook_mod.detect_sync_drift(open_root, 0.0, MagicMock())

    assert f"ticket handoff {ticket_id}" in (result or "")
    assert hook_mod.detect_sync_drift(done_root, 0.0, MagicMock()) is None

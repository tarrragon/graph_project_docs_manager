"""coordination_ticket.py 測試：以 tmp_path 建假 repo。"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import coordination_ticket as ct  # noqa: E402

TODOLIST = """versions:
  - version: "0.5.0"
    status: "completed"
    worklog: "docs/work-logs/v0/v0.5/v0.5.0/"
  - version: "0.6.0"
    status: "active"
    worklog: "docs/work-logs/v0/v0.6/v0.6.0/"
"""
COORD = "status: in_progress\ncoordination: true\n"


def make_repo(tmp_path, tickets, todolist=TODOLIST, override=None):
    if todolist is not None:
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs/todolist.yaml").write_text(todolist, encoding="utf-8")
    for ticket_id, fm in tickets.items():
        version = ticket_id.split("-")[0]
        minor = ".".join(version.split(".")[:2])
        d = tmp_path / f"docs/work-logs/v0/v{minor}/v{version}/tickets"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{ticket_id}.md").write_text(f"---\nid: {ticket_id}\n{fm}---\n# body\n", encoding="utf-8")
    if override:
        cfg = tmp_path / ".claude/project-integration"
        cfg.mkdir(parents=True)
        (cfg / "multi-session.json").write_text(json.dumps({"coordinationTicket": override}))
    return tmp_path


def test_one_ticket_ok(tmp_path):
    make_repo(tmp_path, {"0.6.0-W1-099": COORD, "0.6.0-W1-100": "status: in_progress\n"})
    r = ct.resolve_coordination_ticket(tmp_path)
    assert (r["kind"], r["ticket"], r["source"]) == ("ok", "0.6.0-W1-099", "auto")


def test_none(tmp_path):
    make_repo(tmp_path, {"0.6.0-W1-100": "status: in_progress\n"})
    assert ct.resolve_coordination_ticket(tmp_path)["kind"] == "none"


def test_multiple(tmp_path):
    make_repo(tmp_path, {"0.6.0-W1-099": COORD, "0.6.0-W1-101": COORD})
    r = ct.resolve_coordination_ticket(tmp_path)
    assert r["kind"] == "multiple"
    assert [c["ticket"] for c in r["candidates"]] == ["0.6.0-W1-099", "0.6.0-W1-101"]


def test_override_open_wins(tmp_path):
    make_repo(tmp_path, {"0.6.0-W1-099": COORD, "0.6.0-W1-050": "status: pending\n"},
              override="0.6.0-W1-050")
    r = ct.resolve_coordination_ticket(tmp_path)
    assert (r["kind"], r["ticket"], r["source"]) == ("ok", "0.6.0-W1-050", "override")


def test_override_closed_falls_back_with_warning(tmp_path):
    make_repo(tmp_path, {"0.6.0-W1-099": COORD, "0.5.0-W1-349": "status: completed\n"},
              override="0.5.0-W1-349")
    r = ct.resolve_coordination_ticket(tmp_path)
    assert (r["kind"], r["ticket"], r["source"]) == ("ok", "0.6.0-W1-099", "auto")
    assert any("0.5.0-W1-349" in w and "已結案" in w for w in r["warnings"])


def test_call_override_beats_config(tmp_path):
    make_repo(tmp_path, {"0.6.0-W1-099": COORD, "0.6.0-W1-050": "status: pending\n"},
              override="0.5.0-W1-349")
    r = ct.resolve_coordination_ticket(tmp_path, override="0.6.0-W1-050")
    assert r["ticket"] == "0.6.0-W1-050" and r["source"] == "override"


def test_todolist_missing_is_error(tmp_path, capsys):
    make_repo(tmp_path, {"0.6.0-W1-099": COORD}, todolist=None)
    r = ct.resolve_coordination_ticket(tmp_path)
    assert r["kind"] == "error" and r["reason"]
    assert "todolist" in capsys.readouterr().err


FOUR_SPACE = """versions:
    - version: "0.6.0"
      status: "active"
      worklog: "docs/work-logs/v0/v0.6/v0.6.0/"
"""
INLINE_STATUS = """versions:
  - status: "active"
    version: "0.6.0"
  - { version: "0.6.0", status: "active" }
"""


@pytest.mark.parametrize("todolist", [FOUR_SPACE, INLINE_STATUS], ids=["four-space", "inline-item"])
def test_unparsable_todolist_is_error(tmp_path, capsys, todolist):
    """E2 正向對照：格式不符不可安靜回 none。"""
    make_repo(tmp_path, {"0.6.0-W1-099": COORD}, todolist=todolist)
    r = ct.resolve_coordination_ticket(tmp_path)
    assert r["kind"] == "error" and "0 個版本" in r["reason"]
    assert "0 個版本" in capsys.readouterr().err


def test_completed_version_coordination_ticket_not_scanned(tmp_path):
    make_repo(tmp_path, {"0.5.0-W1-001": COORD})
    assert ct.resolve_coordination_ticket(tmp_path)["kind"] == "none"


def test_cli_json_fields(tmp_path):
    make_repo(tmp_path, {"0.6.0-W1-099": COORD})
    out = subprocess.run([sys.executable, str(SCRIPTS / "coordination_ticket.py"), "--json",
                          "--project-dir", str(tmp_path)], capture_output=True, text=True)
    data = json.loads(out.stdout)
    assert out.returncode == 0
    assert {"kind", "ticket", "path", "source", "warnings", "candidates", "reason"} <= set(data)


def gap_or_patch_todolist(patch: bool) -> str:
    """下一個 minor 為 planned；patch=True 時另有一個 active 的 patch 版本。"""
    entries = [("0.5.1", "active" if patch else "completed"), ("0.6.0", "planned")]
    return "versions:\n" + "".join(
        f'  - version: "{v}"\n    status: "{s}"\n    worklog: "docs/work-logs/v0/v{v[:3]}/v{v}/"\n'
        for v, s in entries
    )


@pytest.mark.parametrize("patch", [False, True], ids=["gap", "patch"])
def test_coordination_ticket_in_planned_version_found(tmp_path, patch):
    make_repo(tmp_path, {"0.6.0-W1-099": COORD}, todolist=gap_or_patch_todolist(patch))
    r = ct.resolve_coordination_ticket(tmp_path)
    assert (r["kind"], r["ticket"], r["source"]) == ("ok", "0.6.0-W1-099", "auto")
    assert r["version_status"] == "planned"


def test_active_ticket_wins_over_planned(tmp_path):
    make_repo(tmp_path, {"0.5.1-W1-001": COORD, "0.6.0-W1-099": COORD}, todolist=gap_or_patch_todolist(True))
    r = ct.resolve_coordination_ticket(tmp_path)
    assert (r["kind"], r["ticket"], r["version_status"]) == ("ok", "0.5.1-W1-001", "active")


def test_two_planned_tickets_are_multiple(tmp_path):
    make_repo(tmp_path, {"0.6.0-W1-099": COORD, "0.6.0-W1-101": COORD}, todolist=gap_or_patch_todolist(True))
    r = ct.resolve_coordination_ticket(tmp_path)
    assert (r["kind"], r["version_status"]) == ("multiple", "planned")
    assert [c["ticket"] for c in r["candidates"]] == ["0.6.0-W1-099", "0.6.0-W1-101"]


def test_no_ticket_in_active_nor_planned_is_none(tmp_path):
    make_repo(tmp_path, {"0.6.0-W1-099": "status: in_progress\n"}, todolist=gap_or_patch_todolist(True))
    r = ct.resolve_coordination_ticket(tmp_path)
    assert (r["kind"], r["version_status"]) == ("none", None)


# ---------------------------------------------------------------- U1 配對（對應 userTodos.ts parseUserTodos）
LB_TESTS = SCRIPTS.parent.parent / "line-board" / "tests"
CASES_JSON = LB_TESTS / "user-todo-cases.json"
FIXTURES_TS = LB_TESTS / "fixtures.ts"
U1_CASES = json.loads(CASES_JSON.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", U1_CASES, ids=[c["name"] for c in U1_CASES])
def test_parse_user_todos_matches_shared_case(case):
    assert ct.parse_user_todos(case["text"]) == case["expect"]


def _extract_ts_copy(ts_text):
    m = re.search(
        r"// BEGIN user-todo-cases\.json\n.*?String\.raw`(.*?)`\n// END user-todo-cases\.json", ts_text, re.S
    )
    return None if m is None else m.group(1)


def _copy_matches(ts_text, json_text):
    raw = _extract_ts_copy(ts_text)
    if raw is None:
        return False
    try:
        return json.loads(raw) == json.loads(json_text)
    except ValueError:
        return False


def test_fixtures_ts_copy_matches_user_todo_json():
    assert _copy_matches(FIXTURES_TS.read_text(encoding="utf-8"), CASES_JSON.read_text(encoding="utf-8"))


def test_user_todo_drift_guard_detects_changed_copy():
    """E2：副本內容被改、標記遺失，漂移守衛都必須判為不一致。"""
    ts = FIXTURES_TS.read_text(encoding="utf-8")
    drifted = ts.replace("開 L44 session", "開 L45 session", 1)
    assert drifted != ts
    assert not _copy_matches(drifted, CASES_JSON.read_text(encoding="utf-8"))
    assert not _copy_matches("const x = 1", CASES_JSON.read_text(encoding="utf-8"))


def test_parse_user_todos_ignores_fenced_block():
    fence = "`" * 3
    text = f"## Solution\n{fence}\n**用戶待辦**（c）：fence 內\n{fence}\n**用戶待辦**（d）：真的\n"
    assert ct.parse_user_todos(text) == [{"key": "d", "item": "真的"}]
    # fence 未閉合時其後的行都算示例
    assert ct.parse_user_todos(f"## Solution\n{fence}\n**用戶待辦**（c）：x\n") == []


# ---------------------------------------------------------------- 以檔名找票檔與 --locate
NEW_ID = "-".join(("K7M", "0042"))
MISSING_NEW_ID = "-".join(("K7M", "0099"))


def _write_ticket(root, rel_dir, ticket_id, fm="status: pending\n"):
    d = root / "docs/work-logs" / rel_dir
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{ticket_id}.md"
    path.write_text(f"---\nid: {ticket_id}\n{fm}---\n# body\n", encoding="utf-8")
    return path


def test_resolve_ticket_file_by_name(tmp_path):
    new = _write_ticket(tmp_path, "v0/v0.6/v0.6.0/tickets", NEW_ID)
    moved = _write_ticket(tmp_path, "v0/v0.6/v0.6.0/tickets", "0.5.0-W1-510")
    parked = _write_ticket(tmp_path, "backlog/tickets", "0.5.0-W1-511")
    assert ct.resolve_ticket_file(NEW_ID, tmp_path) == new
    assert ct.resolve_ticket_file("0.5.0-W1-510", tmp_path) == moved
    assert ct.resolve_ticket_file("0.5.0-W1-511", tmp_path) == parked
    assert ct.resolve_ticket_file(MISSING_NEW_ID, tmp_path) is None
    assert ct.resolve_ticket_file("0.5.0-W1-999", tmp_path) == (
        tmp_path / "docs/work-logs/v0/v0.5/v0.5.0/tickets/0.5.0-W1-999.md"
    )


def test_override_new_format_ticket(tmp_path):
    make_repo(tmp_path, {}, override=NEW_ID)
    _write_ticket(tmp_path, "v0/v0.6/v0.6.0/tickets", NEW_ID, COORD)
    r = ct.resolve_coordination_ticket(tmp_path)
    assert (r["kind"], r["ticket"], r["source"]) == ("ok", NEW_ID, "override")


def test_cli_locate(tmp_path):
    _write_ticket(tmp_path, "v0/v0.6/v0.6.0/tickets", NEW_ID)
    (tmp_path / "docs/work-logs/v0/x.md").write_text("x", encoding="utf-8")
    out = subprocess.run([sys.executable, str(SCRIPTS / "coordination_ticket.py"), "--locate",
                          NEW_ID, MISSING_NEW_ID, "../x", "--project-dir", str(tmp_path)],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"paths": {
        NEW_ID: f"docs/work-logs/v0/v0.6/v0.6.0/tickets/{NEW_ID}.md",
        MISSING_NEW_ID: None,
        "../x": None,
    }}

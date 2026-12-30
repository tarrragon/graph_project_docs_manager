"""命令入口比對明示的 --version 與票的 version 欄位（4.0.0-W1-1055）。

fixture 在 tmp git repo 放跨版本的票；3.9.0-W1-011 與 K7M-0043 住在 4.1.0，
明示 4.0.0 即為指錯版本。拒絕分支一律比對執行前後全部票檔與 handoff 檔雜湊。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

import pytest
import yaml

from ticket_system.commands import track, track_register
from ticket_system.lib import git_ops, git_utils
from ticket_system.lib.paths import get_tickets_dir
from ticket_system.scripts import ticket as cli

HOME = "4.1.0"
WRONG = "4.0.0"
OLD_ID = "3.9.0-W1-011"
NEW_ID = "K7M-0043"
LOCAL_ID = "4.0.0-W1-001"
TARGET_IDS = [OLD_ID, NEW_ID]


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True)


def _write(directory: str, tid: str, **extra) -> Path:
    fm = {
        "id": tid, "title": f"票 {tid}", "type": "IMP", "status": "pending",
        "version": directory, "wave": 1, "priority": "P2", "what": "w", "when": "n",
        "why": "y", "children": [], "blockedBy": [], "relatedTo": [],
        "spawned_tickets": [], "source_ticket": None, "acceptance": ["[ ] a1"],
        "assigned": False, "created": "2026-04-20",
    }
    fm.update(extra)
    fm = {k: v for k, v in fm.items() if v != "__absent__"}
    path = get_tickets_dir(directory) / f"{tid}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    dumped = yaml.dump(fm, allow_unicode=True, sort_keys=False, width=1000)
    path.write_text(f"---\n{dumped}---\n\n# Body\n", encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("TICKET_SYSTEM_TEST_ISOLATION", "1")
    monkeypatch.chdir(tmp_path)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "todolist.yaml").write_text(
        yaml.dump({"versions": [{"version": v, "status": "active"}
                                for v in ("3.9.0", WRONG, HOME, "4.2.0")]}),
        encoding="utf-8")
    (tmp_path / ".gitignore").write_text(
        "*.md.lock\n.claude/hook-logs/\n.claude/migration-backups/\n", encoding="utf-8")
    _write(HOME, OLD_ID)
    _write(HOME, NEW_ID)
    _write(WRONG, LOCAL_ID)
    pending = tmp_path / ".claude" / "handoff" / "pending"
    pending.mkdir(parents=True)
    for tid in TARGET_IDS:
        (pending / f"{tid}.json").write_text(json.dumps({
            "ticket_id": tid, "direction": "context-refresh", "title": "T",
            "from_status": "pending", "timestamp": "2026-04-20T00:00:00",
        }), encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "seed")
    monkeypatch.setattr(git_utils, "_COMMIT_RETRY_BUDGET_SECONDS", 0.0)
    monkeypatch.setattr(git_utils, "_sleep", lambda _s: None)
    monkeypatch.setattr(git_ops.time, "sleep", lambda _s: None)
    return tmp_path


def _snapshot(root: Path) -> Dict[str, str]:
    files = [p for p in root.rglob("*.md") if ".git" not in p.parts]
    files += list((root / ".claude" / "handoff").rglob("*.json"))
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in files
        if "hook-logs" not in p.parts and "migration-backups" not in p.parts
    }


def _run(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "argv", ["ticket", *argv])
    try:
        return cli.main() or 0
    except SystemExit as exc:
        return int(exc.code or 0)


def _config(repo: Path, *moves) -> str:
    path = repo.parent / f"{repo.name}-moves.yaml"
    path.write_text(yaml.dump({"migrations": [
        {"source": s, "target_version": t} for s, t in moves]}), encoding="utf-8")
    return str(path)


COMMANDS = {
    "set-title": lambda t: ["track", "set-title", t, "新標題"],
    "claim": lambda t: ["track", "claim", t],
    "query": lambda t: ["track", "query", t],
    "add-child-parent": lambda t: ["track", "add-child", t, LOCAL_ID],
    "add-child-child": lambda t: ["track", "add-child", LOCAL_ID, t],
    "set-parent": lambda t: ["track", "set-parent", t, LOCAL_ID],
    "batch-claim": lambda t: ["track", "batch-claim", f"{LOCAL_ID},{t}"],
    "batch-complete": lambda t: ["track", "batch-complete", f"{LOCAL_ID},{t}"],
    "rename": lambda t: ["track", "rename", t, "3.9.0-W1-099"],
    "show": lambda t: ["show", t],
    "handoff": lambda t: ["handoff", t],
    "handoff-next": lambda t: ["handoff", "--next", LOCAL_ID, "--from-ticket-id", t],
    "handoff-auto": lambda t: ["handoff", "--auto", "--from-ticket-id", t,
                               "--direction", "context-refresh"],
    "resume": lambda t: ["resume", t],
    "migrate": lambda t: ["migrate", t, "4.2.0"],
}


@pytest.mark.parametrize("ticket_id", TARGET_IDS)
@pytest.mark.parametrize("name", COMMANDS)
def test_wrong_version_rejected_without_writes(repo, monkeypatch, capsys, name, ticket_id):
    before = _snapshot(repo)
    rc = _run(monkeypatch, *COMMANDS[name](ticket_id), "--version", WRONG)
    out = capsys.readouterr().out
    assert rc != 0
    assert f"{ticket_id} 在 {HOME}" in out
    assert _snapshot(repo) == before


@pytest.mark.parametrize("ticket_id", TARGET_IDS)
def test_wrong_version_config_migrate_rejects_whole_batch(repo, monkeypatch, capsys, ticket_id):
    config = _config(repo, (LOCAL_ID, "4.2.0"), (ticket_id, "4.2.0"))
    before = _snapshot(repo)
    rc = _run(monkeypatch, "migrate", "--config", config, "--version", WRONG)
    assert rc == 2
    assert f"{ticket_id} 在 {HOME}" in capsys.readouterr().out
    assert _snapshot(repo) == before


@pytest.mark.parametrize("version_args", [["--version", HOME], ["--version", f"v{HOME}"], []])
@pytest.mark.parametrize("argv", [
    ["track", "query", OLD_ID],
    ["show", OLD_ID],
    ["track", "set-title", OLD_ID, "新標題"],
    ["resume", OLD_ID],
    ["migrate", OLD_ID, "4.2.0"],
    ["track", "rename", OLD_ID, "3.9.0-W1-099"],
])
def test_matching_or_omitted_version_runs(repo, monkeypatch, capsys, argv, version_args):
    rc = _run(monkeypatch, *argv, *version_args)
    assert rc == 0, capsys.readouterr()


@pytest.mark.parametrize("ticket_id", TARGET_IDS)
def test_migrate_version_equal_to_target_is_still_rejected(repo, monkeypatch, capsys, ticket_id):
    """--version 指目前版本：填目標版本而票在別的版本，不得放行。"""
    before = _snapshot(repo)
    rc = _run(monkeypatch, "migrate", ticket_id, "4.2.0", "--version", "4.2.0")
    assert rc != 0
    assert f"{ticket_id} 在 {HOME}" in capsys.readouterr().out
    assert _snapshot(repo) == before


@pytest.mark.parametrize("by_config", [False, True])
def test_migrate_already_at_target_is_noop(repo, monkeypatch, capsys, by_config):
    argv = (["--config", _config(repo, (OLD_ID, HOME))] if by_config else [OLD_ID, HOME])
    before = _snapshot(repo)
    assert _run(monkeypatch, "migrate", *argv, "--version", WRONG) == 0
    assert "與票不符" not in capsys.readouterr().out
    assert _snapshot(repo) == before


def test_config_migrate_moves_remaining_ticket_on_rerun(repo, monkeypatch, capsys):
    config = _config(repo, (OLD_ID, HOME), (LOCAL_ID, HOME))
    assert _run(monkeypatch, "migrate", "--config", config, "--version", WRONG) == 0, \
        capsys.readouterr()
    assert (get_tickets_dir(HOME) / f"{LOCAL_ID}.md").is_file()


@pytest.mark.parametrize("content_kind", ["absent", "broken", "bad-date"])
def test_unparsable_version_falls_back_to_directory(repo, monkeypatch, capsys, content_kind):
    tid = "3.9.0-W1-020"
    if content_kind == "absent":
        _write(WRONG, tid, version="__absent__")
    else:
        path = _write(WRONG, tid)
        bad = "title: [unclosed\n" if content_kind == "broken" else "created: 2026-02-30\n"
        text = path.read_text(encoding="utf-8").replace("created: '2026-04-20'\n", "")
        path.write_text(text.replace("---\n", "---\n" + bad, 1), encoding="utf-8")
    before = _snapshot(repo)
    assert _run(monkeypatch, "track", "set-title", tid, "x", "--version", HOME) == 1
    assert f"{tid} 在 {WRONG}" in capsys.readouterr().out
    assert _snapshot(repo) == before


def test_unreadable_ticket_rejected_with_stderr(repo, monkeypatch, capsys):
    path = get_tickets_dir(HOME) / f"{OLD_ID}.md"
    path.write_bytes(path.read_bytes() + b"\xff\xfe\n")
    before = _snapshot(repo)
    assert _run(monkeypatch, "track", "set-title", OLD_ID, "x", "--version", HOME) == 1
    assert "UnicodeDecodeError" in capsys.readouterr().err
    assert _snapshot(repo) == before


@pytest.mark.parametrize("argv", [["track", "query"], ["show"], ["resume"]])
def test_missing_ticket_still_reports_not_found(repo, monkeypatch, capsys, argv):
    missing = "3.9.0-W1-777"
    assert _run(monkeypatch, *argv, missing, "--version", WRONG) != 0
    output = capsys.readouterr()
    assert "與票不符" not in output.out
    assert "找不到" in output.out + output.err


@pytest.mark.parametrize("version_args", [[], ["--version", WRONG]])
@pytest.mark.parametrize("duplicated", [LOCAL_ID, f"{LOCAL_ID}.1"])
@pytest.mark.parametrize("by_config", [False, True])
def test_migrate_refuses_duplicate_ticket_files(
    repo, monkeypatch, capsys, by_config, duplicated, version_args
):
    _write(WRONG, duplicated)
    other = _write("3.9.0", duplicated)
    argv = (["--config", _config(repo, (LOCAL_ID, "4.2.0"))] if by_config
            else [LOCAL_ID, "4.2.0"])
    before = _snapshot(repo)
    rc = _run(monkeypatch, "migrate", *argv, *version_args)
    out = capsys.readouterr().out
    assert rc == (2 if by_config else 1)
    assert str(other) in out
    assert str(get_tickets_dir(WRONG) / f"{duplicated}.md") in out
    assert _snapshot(repo) == before


# --- 列舉 track 子命令：帶 --version 的單票命令必須經過比對 ---

_NON_TICKET_POSITIONALS = frozenset({
    "value", "new_id", "new_parent_id", "files", "content", "sr_label", "exp_label",
    "index", "phase", "agent", "agent_name", "topic",
})


def _track_subparsers() -> Dict[str, argparse.ArgumentParser]:
    parser = argparse.ArgumentParser()
    top = parser.add_subparsers(dest="command")
    track_register(top)
    for action in top.choices["track"]._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    raise AssertionError("track 沒有子命令")


def _unchecked(choices, agnostic) -> List[str]:
    problems = []
    checked = set(track._VERSION_CHECKED_ARG_NAMES)
    for name, sub in choices.items():
        if not any("--version" in a.option_strings for a in sub._actions):
            continue
        positionals = {a.dest for a in sub._actions if not a.option_strings}
        unknown = positionals - checked - _NON_TICKET_POSITIONALS
        if unknown:
            problems.append(f"{name}: 未知位置參數 {sorted(unknown)}")
        if positionals & checked and name in agnostic:
            problems.append(f"{name}: agnostic 分派繞過比對")
    return problems


def test_every_versioned_track_command_is_checked():
    assert _unchecked(_track_subparsers(), track._create_version_agnostic_handlers()) == []


@pytest.mark.parametrize("positional,agnostic", [("other_ticket", {}), ("ticket_id", {"fake": 0})])
def test_enumeration_turns_red_for_injected_command(positional, agnostic):
    fake = argparse.ArgumentParser()
    fake.add_argument(positional)
    fake.add_argument("--version")
    assert len(_unchecked({"fake": fake}, agnostic)) == 1

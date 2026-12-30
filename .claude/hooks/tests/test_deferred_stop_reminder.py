"""Stop 只記訊號、UserPromptSubmit 併送的測試。

evaluate-session（Stop）寫評估訊號檔，session-experience-persistence-reminder（Stop）
寫票號檔，deferred-stop-reminder-inject-hook（UserPromptSubmit）比對三個檔、寫已送出檔。
"""

import importlib
import json
import logging
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parent.parent
CLAUDE_DIR = HOOKS_DIR.parent
EVAL_SCRIPT = CLAUDE_DIR / "skills" / "continuous-learning" / "evaluate-session.py"
INJECT_HOOK = HOOKS_DIR / "deferred-stop-reminder-inject-hook.py"

sys.path.insert(0, str(CLAUDE_DIR))

SID = "s-1"
LOG = logging.getLogger("test-deferred-stop")


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "CLAUDE.md").write_text("x", encoding="utf-8")
    monkeypatch.setenv("HOOK_TEST_ISOLATION", "1")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _lib():
    return importlib.import_module("lib.deferred_stop_reminder")


def _state(project, kind):
    return project / ".claude" / "hook-state" / "deferred-stop-{}-{}.json".format(kind, SID)


def _line(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"


def _human(text="hi"):
    return _line({"type": "user", "message": {"role": "user", "content": text}})


def _tool(name, **tool_input):
    block = {"type": "tool_use", "name": name, "input": tool_input}
    return _line({"type": "assistant", "message": {"role": "assistant", "content": [block]}})


def _transcript(project, *extra, humans=12):
    path = project / "t.jsonl"
    path.write_text(_human() * humans + "".join(extra), encoding="utf-8")
    return path


def _append(path, *lines):
    with path.open("a", encoding="utf-8") as f:
        f.write("".join(lines))


def _run(script, payload):
    return subprocess.run(
        [sys.executable, str(script)], input=json.dumps(payload),
        capture_output=True, text=True, timeout=60, env=os.environ.copy(),
    )


def _stop(path, **extra):
    payload = {"session_id": SID, "transcript_path": str(path), "hook_event_name": "Stop"}
    payload.update(extra)
    proc = _run(EVAL_SCRIPT, payload)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""
    return proc


def _prompt(payload=None):
    base = {"session_id": SID, "hook_event_name": "UserPromptSubmit", "prompt": "go"}
    proc = _run(INJECT_HOOK, base if payload is None else payload)
    assert proc.returncode == 0, proc.stderr
    if not proc.stdout.strip():
        return None
    hso = json.loads(proc.stdout)["hookSpecificOutput"]
    assert hso["hookEventName"] == "UserPromptSubmit"
    return hso["additionalContext"]


def _elapse(project, seconds):
    """模擬時間經過：已記錄的送出時間與寫入時間一起往前推。"""
    for kind, field in (("sent", "eval_sent_at"), ("eval", "last_write_at")):
        path = _state(project, kind)
        data = json.loads(path.read_text(encoding="utf-8"))
        data[field] -= seconds
        path.write_text(json.dumps(data), encoding="utf-8")


@contextmanager
def _read_only_state_dir(project):
    directory = project / ".claude" / "hook-state"
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o500)
    try:
        yield
    finally:
        directory.chmod(0o700)


def _add_tickets(*ids):
    assert _lib().record_signal({"session_id": SID}, LOG, tickets=list(ids))


class TestEvaluateRecords:
    @pytest.mark.parametrize("line", [
        _tool("Edit", file_path="a"),
        _tool("Write", file_path="a"),
        _tool("NotebookEdit", notebook_path="a"),
        _tool("Bash", command="git -C /x commit -m m"),
        _tool("Bash", command="ticket track append-log 1 --section Solution x"),
        _tool("Bash", command="ticket create --what x"),
    ])
    def test_write_actions_are_counted(self, project, line):
        _stop(_transcript(project, line))
        data = json.loads(_state(project, "eval").read_text(encoding="utf-8"))
        assert data["write_actions"] == 1
        assert data["user_messages"] == 12

    @pytest.mark.parametrize("command", [
        "git status", "echo 'git commit'", "ticket track full 1", "grep 'ticket track claim' f",
    ])
    def test_read_commands_are_not_counted(self, project, command):
        _stop(_transcript(project, _tool("Bash", command=command)))
        data = json.loads(_state(project, "eval").read_text(encoding="utf-8"))
        assert data["write_actions"] == 0
        assert data["last_write_at"] is None

    def test_only_new_content_is_read(self, project):
        path = _transcript(project, _tool("Edit", file_path="a"))
        _stop(path)
        _append(path, _human(), _tool("Write", file_path="b"))
        _stop(path)
        data = json.loads(_state(project, "eval").read_text(encoding="utf-8"))
        assert data["write_actions"] == 2
        assert data["user_messages"] == 13
        assert data["offset"] == path.stat().st_size

    def test_learned_dir_is_not_created(self, project):
        _stop(_transcript(project, _tool("Edit", file_path="a")))
        assert not (project / ".claude" / "skills").exists()

    def test_short_session_records_nothing(self, project):
        _stop(_transcript(project, _tool("Edit", file_path="a"), humans=3))
        assert not _state(project, "eval").exists()


class TestInjection:
    def test_first_injection_needs_only_a_write(self, project):
        _stop(_transcript(project, _tool("Edit", file_path="a")))
        text = _prompt()
        assert text
        lines = text.splitlines()
        assert len(lines) <= 3
        assert "沒有就不必回覆" in lines[0]
        assert "是否被用戶糾正流程或判斷" in text
        assert ".claude/pm-rules/pm-quality-baseline.md" in text
        assert "糾正條款" in text

    def test_same_signal_is_not_injected_twice(self, project):
        _stop(_transcript(project, _tool("Edit", file_path="a")))
        assert _prompt()
        assert _prompt() is None
        _elapse(project, 3600)
        assert _prompt() is None

    def test_no_write_no_injection(self, project):
        _stop(_transcript(project, _tool("Read", file_path="a")))
        assert _prompt() is None

    def test_no_new_write_after_30_minutes(self, project):
        path = _transcript(project, _tool("Edit", file_path="a"))
        _stop(path)
        assert _prompt()
        _elapse(project, 3600)
        _append(path, _human())
        _stop(path)
        assert _prompt() is None

    def test_new_write_under_30_minutes_waits(self, project):
        path = _transcript(project, _tool("Edit", file_path="a"))
        _stop(path)
        assert _prompt()
        _elapse(project, 29 * 60)
        _append(path, _tool("Edit", file_path="b"))
        _stop(path)
        # 有新寫入，距上次送出 29 分鐘
        assert _prompt() is None
        _elapse(project, 2 * 60)
        assert _prompt()

    def test_tickets_only(self, project):
        _add_tickets("A-1", "A-2")
        text = _prompt()
        assert "A-1" in text and "A-2" in text
        assert "沒有就不必回覆" in text.splitlines()[0]
        assert "糾正" not in text
        assert _prompt() is None

    def test_five_tickets_are_all_listed(self, project):
        ids = ["A-{}".format(n) for n in range(1, 6)]
        _add_tickets(*ids)
        text = _prompt()
        assert all(i in text for i in ids)
        assert "等 5 張" not in text

    def test_six_tickets_list_five_and_total(self, project):
        ids = ["A-{}".format(n) for n in range(1, 7)]
        _add_tickets(*ids)
        text = _prompt()
        assert [i for i in ids if i in text] == ids[:5]
        assert "等 6 張" in text
        assert _prompt() is None

    def test_new_ticket_sends_only_the_new_one(self, project):
        _add_tickets("A-1")
        assert _prompt()
        _add_tickets("A-1", "A-2")
        text = _prompt()
        assert "A-2" in text and "A-1" not in text

    def test_both_signals_make_one_message(self, project):
        _stop(_transcript(project, _tool("Edit", file_path="a")))
        _add_tickets("A-1")
        proc = _run(INJECT_HOOK, {"session_id": SID, "hook_event_name": "UserPromptSubmit"})
        data = json.loads(proc.stdout)  # 只有一份 JSON
        text = data["hookSpecificOutput"]["additionalContext"]
        assert "A-1" in text and "糾正" in text
        assert len(text.splitlines()) <= 3
        assert _prompt() is None

    def test_signal_survives_compact_in_same_session(self, project):
        path = _transcript(project, _tool("Edit", file_path="a"))
        _stop(path)
        _append(path, _line({"type": "system", "subtype": "compact_boundary"}))
        assert _prompt({"session_id": SID, "hook_event_name": "UserPromptSubmit",
                        "prompt": "after compact"})

    def test_rewritten_shorter_transcript_is_read_from_start(self, project):
        path = _transcript(project, _tool("Edit", file_path="a"), humans=40)
        _stop(path)
        _transcript(project, _tool("Edit", file_path="b"), humans=12)
        _stop(path)
        data = json.loads(_state(project, "eval").read_text(encoding="utf-8"))
        assert data["offset"] == path.stat().st_size
        assert data["write_actions"] == 2


class TestFailOpen:
    """異常一律 exit 0、不輸出、寫日誌。"""

    def _logs(self, project, name):
        files = (project / ".claude" / "hook-logs" / name).glob("*.log")
        return "".join(f.read_text(encoding="utf-8") for f in files)

    @pytest.mark.parametrize("kind", ["eval", "tickets", "sent"])
    def test_corrupt_state(self, project, kind):
        if kind == "tickets":
            _add_tickets("A-1")
        else:
            _stop(_transcript(project, _tool("Edit", file_path="a")))
        _state(project, kind).write_text("{not json", encoding="utf-8")
        assert _prompt() is None
        assert "狀態檔" in self._logs(project, "deferred-stop-reminder-inject")

    def test_corrupt_sent_file_heals(self, project):
        _add_tickets("A-1")
        _state(project, "sent").write_text("[]", encoding="utf-8")
        assert _prompt() is None
        _add_tickets("A-2")
        assert "A-2" in _prompt()

    def test_unwritable_state_on_stop(self, project):
        with _read_only_state_dir(project):
            _stop(_transcript(project, _tool("Edit", file_path="a")))
        assert not _state(project, "eval").exists()
        assert "狀態檔寫入失敗" in self._logs(project, "evaluate-session")

    def test_unwritable_state_on_prompt(self, project):
        _add_tickets("A-1")
        with _read_only_state_dir(project):
            assert _prompt() is None
        assert "狀態檔寫入失敗" in self._logs(project, "deferred-stop-reminder-inject")
        assert "A-1" in _prompt()

    def test_unreadable_state_on_prompt(self, project):
        _add_tickets("A-1")
        _state(project, "sent").mkdir()  # 以目錄佔位：已送出檔讀不到
        assert _prompt() is None
        assert "狀態檔讀不到" in self._logs(project, "deferred-stop-reminder-inject")

    def test_unreadable_transcript(self, project):
        _stop(project / "missing.jsonl")
        assert "transcript" in self._logs(project, "evaluate-session")
        directory = project / "dir.jsonl"
        directory.mkdir()
        _stop(directory)
        assert not _state(project, "eval").exists()

    def test_missing_session_id(self, project):
        path = _transcript(project, _tool("Edit", file_path="a"))
        proc = _run(EVAL_SCRIPT, {"transcript_path": str(path)})
        assert proc.returncode == 0 and proc.stdout == ""
        assert _prompt({"hook_event_name": "UserPromptSubmit"}) is None
        assert not (project / ".claude" / "hook-state").exists()
        assert "session_id" in self._logs(project, "evaluate-session")
        assert "session_id" in self._logs(project, "deferred-stop-reminder-inject")


def _add_notices(notices):
    assert _lib().record_signal({"session_id": SID}, LOG, notices=notices)


class TestNotices:
    """票務提交訊息：ticket-md-auto-commit 寫 notices 檔，下一則 prompt 併送一次。"""

    def test_sent_once(self, project):
        _add_notices({"marker:a": "A-1 的票面提交失敗"})
        assert _prompt() == "[票務提交] A-1 的票面提交失敗"
        _add_notices({"marker:a": "A-1 的票面提交失敗"})
        assert _prompt() is None

    def test_cleared_before_prompt_is_not_sent(self, project):
        _add_notices({"marker:a": "x"})
        _add_notices({})
        assert _prompt() is None

    def test_empty_notices_create_no_file(self, project):
        _add_notices({})
        assert not _state(project, "notices").exists()

    def test_unchanged_notices_are_not_rewritten(self, project):
        _add_notices({"marker:a": "x"})
        before = _state(project, "notices").stat().st_ino
        _add_notices({"marker:a": "x"})
        assert _state(project, "notices").stat().st_ino == before

    def test_three_listed_and_rest_counted(self, project):
        _add_notices({"k{}".format(n): "m{}".format(n) for n in (5, 3, 1, 4, 2)})
        assert _prompt().splitlines() == [
            "[票務提交] m1", "[票務提交] m2", "[票務提交] m3",
            "[票務提交] 另有 2 則，見 .claude/hook-logs/ticket-md-auto-commit/",
        ]
        assert _prompt() is None

    def test_notices_follow_existing_lines(self, project):
        _add_tickets("A-1")
        _add_notices({"marker:a": "x"})
        lines = _prompt().splitlines()
        assert "A-1" in lines[0] and lines[1] == "[票務提交] x"

    def test_corrupt_sent_file_treats_notices_as_sent(self, project):
        _add_notices({"marker:a": "x"})
        _state(project, "sent").write_text("[]", encoding="utf-8")
        assert _prompt() is None
        assert _prompt() is None

    def test_wrong_field_type_fails_open(self, project):
        _add_notices({"marker:a": "x"})
        _state(project, "notices").write_text('{"notices": ["x"]}', encoding="utf-8")
        assert _prompt() is None

    def test_unwritable_state_fails_open(self, project):
        with _read_only_state_dir(project):
            assert not _lib().record_signal({"session_id": SID}, LOG, notices={"k": "x"})
        assert _prompt() is None

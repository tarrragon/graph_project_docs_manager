"""Stop 提醒類 hook 的輸出與記錄測試。

涵蓋 session-experience-persistence-reminder 與 evaluate-session：
- Stop 只記訊號，不輸出 additionalContext 與 decision block
- stop_hook_active 為真時不掃描、不記錄
- 併送端行為見 test_deferred_stop_reminder.py
"""

import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parent.parent
CLAUDE_DIR = HOOKS_DIR.parent
EVAL_SCRIPT = CLAUDE_DIR / "skills" / "continuous-learning" / "evaluate-session.py"
REMINDER_PATH = HOOKS_DIR / "session-experience-persistence-reminder-hook.py"

sys.path.insert(0, str(CLAUDE_DIR))


@pytest.fixture(autouse=True)
def isolated_project(tmp_path, monkeypatch):
    (tmp_path / "CLAUDE.md").write_text("x", encoding="utf-8")
    monkeypatch.setenv("HOOK_TEST_ISOLATION", "1")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))


def _load_reminder_module():
    spec = importlib.util.spec_from_file_location("persistence_reminder_hook", REMINDER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tk(tid):
    return {"id": tid, "title": f"title-{tid}", "type": "ANA"}


def _run_stop(module, monkeypatch, capsys, tmp_path, payload, tickets):
    """假掃描清單，走真實節流與記錄邏輯，回傳 (stdout, 掃描次數)。"""
    calls = []

    def fake_scan(logger):
        calls.append(1)
        return tickets

    monkeypatch.setattr(module, "scan_tickets", fake_scan)
    monkeypatch.setattr(module, "get_state_dir", lambda: tmp_path / ".claude" / "hook-state")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert module.main() == 0
    out = capsys.readouterr().out
    assert "additionalContext" not in out
    assert '"decision"' not in out
    return out, len(calls)


def _state(tmp_path, name):
    return tmp_path / ".claude" / "hook-state" / name


def _recorded(tmp_path, session="s1"):
    path = _state(tmp_path, f"deferred-stop-tickets-{session}.json")
    return json.loads(path.read_text())["tickets"] if path.exists() else None


class TestPersistenceReminder:
    def test_tickets_recorded_without_output(self, monkeypatch, capsys, tmp_path):
        module = _load_reminder_module()
        out, _ = _run_stop(module, monkeypatch, capsys, tmp_path, {"session_id": "s1"}, [_tk("A-1")])
        assert "A-1" not in out
        assert _recorded(tmp_path) == ["A-1"]

    def test_stop_hook_active_true_scans_nothing(self, monkeypatch, capsys, tmp_path):
        module = _load_reminder_module()
        _, calls = _run_stop(
            module, monkeypatch, capsys, tmp_path,
            {"session_id": "s1", "stop_hook_active": True}, [_tk("A-1")],
        )
        assert calls == 0
        assert not (tmp_path / ".claude" / "hook-state").exists()

    def test_no_tickets_records_nothing(self, monkeypatch, capsys, tmp_path):
        module = _load_reminder_module()
        _run_stop(module, monkeypatch, capsys, tmp_path, {"session_id": "s1"}, [])
        assert _recorded(tmp_path) is None


class TestPersistenceReminderThrottle:
    def test_same_session_same_list_recorded_once(self, monkeypatch, capsys, tmp_path):
        module = _load_reminder_module()
        tickets = [_tk("A-1"), _tk("A-2")]
        _run_stop(module, monkeypatch, capsys, tmp_path, {"session_id": "s1"}, tickets)
        state = json.loads(_state(tmp_path, "persistence-reminder-s1.json").read_text())
        assert state["notified_ids"] == ["A-1", "A-2"]
        before = _state(tmp_path, "deferred-stop-tickets-s1.json").stat().st_mtime_ns
        _run_stop(module, monkeypatch, capsys, tmp_path, {"session_id": "s1"}, tickets)
        assert _state(tmp_path, "deferred-stop-tickets-s1.json").stat().st_mtime_ns == before

    def test_new_ticket_is_added(self, monkeypatch, capsys, tmp_path):
        module = _load_reminder_module()
        _run_stop(module, monkeypatch, capsys, tmp_path, {"session_id": "s1"}, [_tk("A-1")])
        _run_stop(module, monkeypatch, capsys, tmp_path, {"session_id": "s1"}, [_tk("A-1"), _tk("A-3")])
        assert _recorded(tmp_path) == ["A-1", "A-3"]

    def test_different_sessions_each_recorded(self, monkeypatch, capsys, tmp_path):
        module = _load_reminder_module()
        for sid in ("s1", "s2"):
            _run_stop(module, monkeypatch, capsys, tmp_path, {"session_id": sid}, [_tk("A-1")])
            assert _recorded(tmp_path, sid) == ["A-1"]

    def test_missing_session_id_records_nothing(self, monkeypatch, capsys, tmp_path):
        module = _load_reminder_module()
        _run_stop(module, monkeypatch, capsys, tmp_path, {}, [_tk("A-1")])
        assert not (tmp_path / ".claude" / "hook-state").exists()

    def test_corrupt_notified_state_still_records(self, monkeypatch, capsys, tmp_path):
        module = _load_reminder_module()
        _state(tmp_path, "x").parent.mkdir(parents=True)
        _state(tmp_path, "persistence-reminder-s1.json").write_text("{not json")
        _run_stop(module, monkeypatch, capsys, tmp_path, {"session_id": "s1"}, [_tk("A-1")])
        assert _recorded(tmp_path) == ["A-1"]

    def test_failed_record_does_not_mark_notified(self, monkeypatch, capsys, tmp_path):
        module = _load_reminder_module()
        monkeypatch.setattr(module, "record_signal", lambda *a, **k: False)
        _run_stop(module, monkeypatch, capsys, tmp_path, {"session_id": "s1"}, [_tk("A-1")])
        assert not _state(tmp_path, "persistence-reminder-s1.json").exists()

    def test_session_id_sanitized_in_filename(self, monkeypatch, capsys, tmp_path):
        module = _load_reminder_module()
        _run_stop(module, monkeypatch, capsys, tmp_path, {"session_id": "../x/y"}, [_tk("A-1")])
        names = sorted(p.name for p in (tmp_path / ".claude" / "hook-state").iterdir())
        assert names == ["deferred-stop-tickets-___x_y.json", "persistence-reminder-___x_y.json"]


def _run_eval(tmp_path, payload, with_transcript_path=True, transcript_exists=True, user_messages=60):
    """payload 形狀以實測 Stop payload 為準：transcript_path 為檔案路徑，平台不設
    CLAUDE_TRANSCRIPT_PATH 環境變數（測試中明確移除，防止舊來源假綠）。"""
    transcript = tmp_path / "t.jsonl"
    if transcript_exists:
        transcript.write_text('{"type":"user"}\n' * user_messages, encoding="utf-8")
    payload = dict(payload, session_id="s1")
    if with_transcript_path:
        payload["transcript_path"] = str(transcript)
    env = os.environ.copy()
    env.pop("CLAUDE_TRANSCRIPT_PATH", None)
    proc = subprocess.run(
        [sys.executable, str(EVAL_SCRIPT)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(tmp_path),
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""
    return _state(tmp_path, "deferred-stop-eval-s1.json")


class TestEvaluateSession:
    def test_long_session_records_without_output(self, tmp_path):
        assert _run_eval(tmp_path, {}).exists()
        logs = list((tmp_path / ".claude" / "hook-logs" / "evaluate-session").glob("*.log"))
        assert logs and "已記錄" in logs[0].read_text(encoding="utf-8")

    def test_short_session_records_nothing(self, tmp_path):
        assert not _run_eval(tmp_path, {}, user_messages=3).exists()

    def test_no_transcript_path_records_nothing(self, tmp_path):
        assert not _run_eval(tmp_path, {}, with_transcript_path=False).exists()

    def test_transcript_file_missing_fails_open(self, tmp_path):
        assert not _run_eval(tmp_path, {}, transcript_exists=False).exists()

    def test_stop_hook_active_true_records_nothing(self, tmp_path):
        assert not _run_eval(tmp_path, {"stop_hook_active": True}).exists()

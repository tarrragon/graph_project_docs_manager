#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hook-liveness-summary-hook.py 測試

驗證彙整入口正確區分「已載入 / 本 session 從未觸發 / 未涵蓋（無探針）」
三類清單，且不誤把當前（剛啟動、尚無實質資料的）session 自己的檔案
當作比對基準。
"""

import importlib.util
import json
import logging
import os
import subprocess
import time
from pathlib import Path

_HOOK_DIR = Path(__file__).resolve().parent.parent
_HOOK_PATH = _HOOK_DIR / "hook-liveness-summary-hook.py"

_spec = importlib.util.spec_from_file_location("hook_liveness_summary", _HOOK_PATH)
summary_hook = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(summary_hook)

_test_logger = logging.getLogger("test-hook-liveness-summary")


def _write_settings(root: Path, hook_files):
    settings_dir = root / ".claude"
    settings_dir.mkdir(parents=True, exist_ok=True)
    hooks_entries = [
        {"command": "$CLAUDE_PROJECT_DIR/.claude/hooks/{}.py".format(name)}
        for name in hook_files
    ]
    settings = {"hooks": {"SessionStart": [{"hooks": hooks_entries}]}}
    (settings_dir / "settings.json").write_text(
        json.dumps(settings), encoding="utf-8"
    )


def _write_hook_file(root: Path, name: str, covered: bool):
    hooks_dir = root / ".claude" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    body = "run_hook_safely(main, '{}')\n".format(name) if covered else "pass\n"
    (hooks_dir / "{}.py".format(name)).write_text(body, encoding="utf-8")


def _write_liveness_file(root: Path, session_id: str, hook_names):
    liveness_dir = root / ".claude" / "hook-logs" / "_liveness"
    liveness_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps({"hook": name, "session_id": session_id, "pid": 1, "ts": "t"})
        for name in hook_names
    ]
    path = liveness_dir / "{}.jsonl".format(session_id)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class TestRegisteredHookNames:
    def test_extracts_hooks_dir_py_files_only(self):
        settings = {
            "hooks": {
                "SessionStart": [
                    {
                        "hooks": [
                            {"command": "$CLAUDE_PROJECT_DIR/.claude/hooks/foo.py"},
                            {
                                "command": "$CLAUDE_PROJECT_DIR/.claude/skills/x/hooks/bar.py"
                            },
                            {"command": "uv run $CLAUDE_PROJECT_DIR/.claude/hooks/baz.py"},
                        ]
                    }
                ]
            }
        }
        names = summary_hook._registered_hook_names(settings)
        assert "foo" in names
        assert "baz" in names
        assert "bar" not in names


class TestCoveredByRunHookSafely:
    def test_distinguishes_covered_and_uncovered(self, tmp_path):
        _write_hook_file(tmp_path, "covered-hook", covered=True)
        _write_hook_file(tmp_path, "uncovered-hook", covered=False)

        covered = summary_hook._covered_by_run_hook_safely(
            tmp_path, {"covered-hook", "uncovered-hook", "missing-hook"}
        )

        assert covered == {"covered-hook"}


class TestMostRecentCompletedLivenessFile:
    def test_excludes_current_session_file(self, tmp_path):
        _write_liveness_file(tmp_path, "prev-session", ["hook-a"])
        _write_liveness_file(tmp_path, "current-session", ["hook-liveness-summary"])

        result = summary_hook._most_recent_completed_liveness_file(
            tmp_path, exclude_session_id="current-session"
        )

        assert result.stem == "prev-session"

    def test_skips_pytest_prefixed_file_even_when_newest(self, tmp_path):
        _write_liveness_file(tmp_path, "prev-session", ["hook-a"])
        newest = _write_liveness_file(tmp_path, "pytest-1-abcd", ["hook-a"])
        os.utime(newest, (time.time() + 100, time.time() + 100))

        result = summary_hook._most_recent_completed_liveness_file(
            tmp_path, exclude_session_id="current-session"
        )

        assert result.stem == "prev-session"

    def test_selection_unchanged_without_prefixed_file(self, tmp_path):
        old = _write_liveness_file(tmp_path, "older", ["hook-a"])
        os.utime(old, (time.time() - 100, time.time() - 100))
        _write_liveness_file(tmp_path, "newer", ["hook-a"])

        result = summary_hook._most_recent_completed_liveness_file(
            tmp_path, exclude_session_id="current-session"
        )

        assert result.stem == "newer"

    def test_returns_none_when_no_liveness_dir(self, tmp_path):
        result = summary_hook._most_recent_completed_liveness_file(
            tmp_path, exclude_session_id="anything"
        )
        assert result is None


class TestInvokedHookNames:
    def test_parses_jsonl_lines(self, tmp_path):
        _write_liveness_file(tmp_path, "s1", ["hook-a", "hook-b"])
        liveness_file = tmp_path / ".claude" / "hook-logs" / "_liveness" / "s1.jsonl"

        invoked = summary_hook._invoked_hook_names(liveness_file)

        assert invoked == {"hook-a", "hook-b"}

    def test_skips_malformed_lines(self, tmp_path):
        liveness_dir = tmp_path / ".claude" / "hook-logs" / "_liveness"
        liveness_dir.mkdir(parents=True)
        f = liveness_dir / "s2.jsonl"
        f.write_text('not-json\n{"hook": "ok-hook"}\n', encoding="utf-8")

        invoked = summary_hook._invoked_hook_names(f)

        assert invoked == {"ok-hook"}


class TestMainEndToEnd:
    def test_main_reports_three_categories(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            summary_hook, "get_project_root", lambda: tmp_path
        )
        monkeypatch.setattr(summary_hook, "get_code_root", lambda: tmp_path)
        monkeypatch.setenv(summary_hook.ENV_SESSION_ID, "current-session")
        monkeypatch.setattr(
            "sys.stdin", __import__("io").StringIO("")
        )

        _write_settings(tmp_path, ["loaded-hook", "silent-hook", "stub-hook"])
        _write_hook_file(tmp_path, "loaded-hook", covered=True)
        _write_hook_file(tmp_path, "silent-hook", covered=True)
        _write_hook_file(tmp_path, "stub-hook", covered=False)
        _write_liveness_file(tmp_path, "prev-session", ["loaded-hook"])

        exit_code = summary_hook.main()

        assert exit_code == 0

    def test_main_handles_missing_settings_gracefully(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            summary_hook, "get_project_root", lambda: tmp_path
        )
        monkeypatch.setattr(summary_hook, "get_code_root", lambda: tmp_path)
        monkeypatch.setattr(
            "sys.stdin", __import__("io").StringIO("")
        )

        exit_code = summary_hook.main()

        assert exit_code == 0


from lib.hook_registry import merge_dispatch_registry  # noqa: E402


class TestDispatchRegistryMerge:
    """分派程序合併後，被併入的 hook 仍須在『已註冊』監控內。"""

    def _write_registry(self, root, paths):
        reg = root / ".claude" / "hooks"
        reg.mkdir(parents=True)
        (reg / "hook-dispatch-registry.json").write_text(json.dumps(
            {"groups": {"PreToolUse:Bash": {"hooks": [{"path": p} for p in paths]}}}), encoding="utf-8")

    def test_dispatched_hooks_counted_as_registered(self, tmp_path):
        self._write_registry(tmp_path, [".claude/hooks/merged-a-hook.py", ".claude/hooks/merged-b-hook.py"])
        settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "uv run --quiet $CLAUDE_PROJECT_DIR/.claude/hooks/hook-dispatcher.py --group PreToolUse:Bash"}]}]}}
        before = summary_hook._registered_hook_names(settings)
        merge_dispatch_registry(settings, tmp_path, _test_logger)
        after = summary_hook._registered_hook_names(settings)
        assert "merged-a-hook" not in before
        assert {"merged-a-hook", "merged-b-hook"} <= after

    def test_missing_registry_keeps_settings_unchanged(self, tmp_path):
        settings = {"hooks": {}}
        merge_dispatch_registry(settings, tmp_path, _test_logger)
        assert settings == {"hooks": {}}

    def test_unreadable_registry_is_logged_and_ignored(self, tmp_path):
        (tmp_path / ".claude" / "hooks").mkdir(parents=True)
        (tmp_path / ".claude" / "hooks" / "hook-dispatch-registry.json").write_text("{bad", encoding="utf-8")
        settings = {"hooks": {}}
        merge_dispatch_registry(settings, tmp_path, _test_logger)
        assert settings == {"hooks": {}}


def _settings_with_commands(*commands):
    return {
        "hooks": {
            "SessionStart": [
                {"hooks": [{"type": "command", "command": c} for c in commands]}
            ]
        }
    }


class TestBarePathRegistrationWarning:
    """3.3.0-W1-204.6：settings.json 的 hook 註冊沒有直譯器前綴（裸路徑）時，
    SessionStart 以 additionalContext 示警；沒有裸路徑時不輸出。"""

    BARE = "$CLAUDE_PROJECT_DIR/.claude/hooks/bare-hook.py"
    UV = "uv run --quiet $CLAUDE_PROJECT_DIR/.claude/hooks/uv-hook.py"
    PY = "python3 $CLAUDE_PROJECT_DIR/.claude/hooks/py-hook.py"

    def test_detects_bare_path_forms(self):
        settings = _settings_with_commands(
            self.BARE,
            '"$CLAUDE_PROJECT_DIR"/.claude/skills/s/hooks/q.py',
            "${CLAUDE_PROJECT_DIR}/.claude/hooks/b.py",
            self.UV,
            self.PY,
        )
        found = summary_hook._bare_path_registrations(settings)
        assert found == sorted([
            self.BARE,
            '"$CLAUDE_PROJECT_DIR"/.claude/skills/s/hooks/q.py',
            "${CLAUDE_PROJECT_DIR}/.claude/hooks/b.py",
        ])

    def test_warns_when_bare_path_registered(self, capsys):
        settings = _settings_with_commands(self.BARE, self.UV)

        summary_hook._report_bare_path_registrations(settings, _test_logger, None)

        out = capsys.readouterr().out
        assert "hookSpecificOutput" in out
        assert "bare-hook.py" in out
        assert "uv-hook.py" not in out

    def test_silent_when_no_bare_path(self, capsys):
        settings = _settings_with_commands(self.UV, self.PY)

        summary_hook._report_bare_path_registrations(settings, _test_logger, None)

        assert capsys.readouterr().out == ""


class TestNoSubprocessAtStartup:
    def test_main_starts_no_hook_subprocess(self, tmp_path, monkeypatch, capsys):
        """uv 登記且宣告依賴的 hook 存在時，main 仍不起非 git 子行程；裸路徑警告照送。"""
        hooks = tmp_path / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "dep-hook.py").write_text(
            "# /// script\n# dependencies = [\"pyyaml\"]\n# ///\nrun_hook_safely\n", encoding="utf-8")
        settings = _settings_with_commands(
            "uv run --quiet $CLAUDE_PROJECT_DIR/.claude/hooks/dep-hook.py",
            TestBarePathRegistrationWarning.BARE)
        (tmp_path / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        monkeypatch.setattr(summary_hook, "get_code_root", lambda: tmp_path)
        monkeypatch.setattr(summary_hook, "get_project_root", lambda: tmp_path)
        started = []
        real_popen = subprocess.Popen

        class RecordingPopen(real_popen):
            def __init__(self, args, *a, **kw):
                started.append(args)
                super().__init__(args, *a, **kw)

        monkeypatch.setattr(subprocess, "Popen", RecordingPopen)

        assert summary_hook.main() == 0

        assert [a for a in started if a[0] != "git"] == []
        assert "bare-hook.py" in capsys.readouterr().out

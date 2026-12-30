#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Hook liveness 訊號測試

涵蓋：
- mark_hook_entry 寫入格式與 session_id 綁定
- run_hook_safely 於 main_func 之前無條件呼叫 mark_hook_entry（含 main_func
  拋例外時仍已寫入的情形，用以觀察「已進入但崩於 main() 中」）
- 迴歸釘子：delay=True 與 FILE_HANDLER_LEVEL=DEBUG 是「有檔即等於有呼叫」
  保證的實作前提，任何破壞此二者的改動必須紅燈
- project_root 顯式覆寫：mark_hook_entry / run_hook_safely 傳入 project_root
  時，liveness 索引與（run_hook_safely 情境下）業務日誌落在同一自訂 root；
  未傳時兩者維持現行 get_project_root() 行為（向後相容，逐字不變）
"""

import errno
import json
import logging
import sys
from datetime import datetime

import pytest

from lib import hook_logging


@pytest.fixture
def liveness_dir(tmp_path, monkeypatch):
    """隔離 liveness 索引到 tmp_path，並回傳其路徑"""
    monkeypatch.setattr(hook_logging, "get_project_root", lambda: tmp_path)
    return tmp_path / ".claude" / "hook-logs" / hook_logging.LIVENESS_SUBDIR


class TestMarkHookEntry:
    def test_writes_one_jsonl_line_per_call(self, liveness_dir, monkeypatch):
        monkeypatch.setenv(hook_logging.ENV_SESSION_ID, "sess-abc")

        hook_logging.mark_hook_entry("example-hook")

        log_file = liveness_dir / "sess-abc.jsonl"
        assert log_file.exists(), "liveness 索引檔應已建立"
        lines = log_file.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 1
        entry = json.loads(lines[0])
        assert entry["hook"] == "example-hook"
        assert entry["session_id"] == "sess-abc"
        assert "pid" in entry and "ts" in entry

    def test_uses_session_id_env_var_for_filename_and_binding(
        self, liveness_dir, monkeypatch
    ):
        monkeypatch.setenv(hook_logging.ENV_SESSION_ID, "session-xyz")

        hook_logging.mark_hook_entry("another-hook")

        assert (liveness_dir / "session-xyz.jsonl").exists()

    def test_falls_back_to_unknown_session_when_env_missing(
        self, liveness_dir, monkeypatch
    ):
        monkeypatch.delenv(hook_logging.ENV_SESSION_ID, raising=False)

        hook_logging.mark_hook_entry("no-session-hook")

        log_file = liveness_dir / "{}.jsonl".format(hook_logging.UNKNOWN_SESSION_ID)
        assert log_file.exists()
        entry = json.loads(log_file.read_text(encoding="utf-8").strip())
        assert entry["session_id"] == hook_logging.UNKNOWN_SESSION_ID

    def test_two_hooks_same_session_append_to_same_file(
        self, liveness_dir, monkeypatch
    ):
        monkeypatch.setenv(hook_logging.ENV_SESSION_ID, "shared-session")

        hook_logging.mark_hook_entry("hook-a")
        hook_logging.mark_hook_entry("hook-b")

        log_file = liveness_dir / "shared-session.jsonl"
        lines = log_file.read_text(encoding="utf-8").strip().splitlines()
        hooks = {json.loads(line)["hook"] for line in lines}
        assert hooks == {"hook-a", "hook-b"}


class TestRunHookSafelyWritesLivenessBeforeMain:
    def test_liveness_entry_written_even_when_main_raises(
        self, liveness_dir, monkeypatch
    ):
        """main_func 崩潰不應阻止 liveness 訊號已寫入——這正是本票要區分的
        「已載入但崩於 main() 中」與「未被呼叫」兩種情形的關鍵斷言。"""
        monkeypatch.setenv(hook_logging.ENV_SESSION_ID, "crash-session")

        def crashing_main() -> int:
            raise RuntimeError("boom")

        exit_code = hook_logging.run_hook_safely(crashing_main, "crashing-hook")

        assert exit_code == hook_logging.EXIT_ERROR
        log_file = liveness_dir / "crash-session.jsonl"
        assert log_file.exists(), "main_func 崩潰前，liveness 訊號應已落檔"
        entry = json.loads(log_file.read_text(encoding="utf-8").strip())
        assert entry["hook"] == "crashing-hook"

    def test_liveness_entry_written_on_success(self, liveness_dir, monkeypatch):
        monkeypatch.setenv(hook_logging.ENV_SESSION_ID, "ok-session")

        exit_code = hook_logging.run_hook_safely(lambda: 0, "ok-hook")

        assert exit_code == 0
        log_file = liveness_dir / "ok-session.jsonl"
        assert log_file.exists()


class TestLivenessRegressionGuards:
    """迴歸釘子：破壞這兩個常數會使『有檔即等於有呼叫』的既有保證靜默消失。"""

    def test_file_handler_level_is_debug(self):
        assert hook_logging.FILE_HANDLER_LEVEL == logging.DEBUG, (
            "FILE_HANDLER_LEVEL 若被提高（如改為 INFO），run_hook_safely 內"
            "既有的 DEBUG 級『Hook execution time』一行不再落檔，"
            "『有檔即等於有呼叫』的既有保證即靜默消失"
        )

    def test_file_handler_uses_delay_true_lazy_creation(
        self, tmp_path, monkeypatch
    ):
        """delay=True 使『有檔』等價於『有寫入』；若改為 delay=False，
        setup_hook_logging 呼叫當下即建檔，即使從未寫入任何一行，
        亦會被誤判為『已載入且執行中』。"""
        monkeypatch.setattr(hook_logging, "get_project_root", lambda: tmp_path)
        monkeypatch.delenv(hook_logging.ENV_HOOK_DEBUG, raising=False)

        logger = hook_logging.setup_hook_logging("lazy-hook")

        log_dir = tmp_path / ".claude" / "hook-logs" / "lazy-hook"
        existing_before_write = list(log_dir.glob("*.log"))
        assert existing_before_write == [], (
            "setup_hook_logging 呼叫後、尚未寫入任何日誌前，不應已建立日誌檔"
            "（delay=True 的直接可觀察後果）"
        )

        logger.debug("trigger lazy file creation")

        existing_after_write = list(log_dir.glob("*.log"))
        assert len(existing_after_write) == 1, "首次寫入後應已建立唯一日誌檔"


class TestProjectRootOverride:
    """project_root 顯式覆寫：對齊 liveness 索引與業務日誌的 root。"""

    def test_mark_hook_entry_uses_explicit_project_root(self, tmp_path, monkeypatch):
        """傳入 project_root 時，liveness 索引寫入該 root，不呼叫 get_project_root()。"""
        monkeypatch.setenv(hook_logging.ENV_SESSION_ID, "explicit-root-session")

        def _fail_if_called():
            raise AssertionError(
                "傳入 project_root 時不應呼叫無參數 get_project_root()"
            )

        monkeypatch.setattr(hook_logging, "get_project_root", _fail_if_called)

        custom_root = tmp_path / "custom-root"
        hook_logging.mark_hook_entry(
            "explicit-root-hook", project_root=custom_root
        )

        log_file = (
            custom_root / ".claude" / "hook-logs"
            / hook_logging.LIVENESS_SUBDIR / "explicit-root-session.jsonl"
        )
        assert log_file.exists(), "liveness 索引應寫入顯式傳入的 project_root"

    def test_mark_hook_entry_without_project_root_keeps_get_project_root(
        self, liveness_dir, monkeypatch
    ):
        """未傳 project_root 時，維持現行 get_project_root() 行為（向後相容）。"""
        monkeypatch.setenv(hook_logging.ENV_SESSION_ID, "default-root-session")

        hook_logging.mark_hook_entry("default-root-hook")

        assert (liveness_dir / "default-root-session.jsonl").exists()

    def test_run_hook_safely_aligns_liveness_and_business_log_root(
        self, tmp_path, monkeypatch
    ):
        """run_hook_safely 傳入 project_root 時，liveness 索引與業務日誌
        （setup_hook_logging 的 FileHandler）落在同一自訂 root，兩者皆不
        呼叫 get_project_root()（0.2.1-W3-1165 對齊目標的直接驗證）。"""
        monkeypatch.setenv(hook_logging.ENV_SESSION_ID, "aligned-session")

        def _fail_if_called():
            raise AssertionError(
                "傳入 project_root 時不應呼叫無參數 get_project_root()"
            )

        monkeypatch.setattr(hook_logging, "get_project_root", _fail_if_called)

        custom_root = tmp_path / "aligned-root"

        def _logging_main() -> int:
            logging.getLogger("aligned-hook").warning("業務日誌一行")
            return 0

        exit_code = hook_logging.run_hook_safely(
            _logging_main, "aligned-hook", project_root=custom_root
        )
        assert exit_code == 0

        liveness_file = (
            custom_root / ".claude" / "hook-logs"
            / hook_logging.LIVENESS_SUBDIR / "aligned-session.jsonl"
        )
        assert liveness_file.exists(), "liveness 索引應落在自訂 project_root"

        business_log_dir = custom_root / ".claude" / "hook-logs" / "aligned-hook"
        business_logs = list(business_log_dir.glob("*.log"))
        assert len(business_logs) == 1, "業務日誌應落在同一自訂 project_root"

    def test_run_hook_safely_without_project_root_keeps_get_project_root(
        self, liveness_dir, monkeypatch, tmp_path
    ):
        """未傳 project_root 時，run_hook_safely 對 setup_hook_logging 與
        mark_hook_entry 皆維持現行 get_project_root() 行為（向後相容，
        既有 145 個未自訂 project_root 的呼叫端不受影響）。"""
        monkeypatch.setenv(hook_logging.ENV_SESSION_ID, "legacy-session")

        exit_code = hook_logging.run_hook_safely(lambda: 0, "legacy-hook")
        assert exit_code == 0

        liveness_file = liveness_dir / "legacy-session.jsonl"
        assert liveness_file.exists()

        business_log_dir = tmp_path / ".claude" / "hook-logs" / "legacy-hook"
        assert business_log_dir.exists(), (
            "未傳 project_root 時，業務日誌目錄仍應由 get_project_root()"
            "（已由 liveness_dir fixture 隔離至 tmp_path）解析建立"
        )


LOG_HOOK = "unwritable-log-hook"


def _prepare_log(root, situation):
    """把當日日誌檔做成指定的不可寫情形；writable 不處理。"""
    logs = root / ".claude" / "hook-logs"
    today = datetime.now().strftime(hook_logging.TIMESTAMP_FORMAT)
    log_file = logs / LOG_HOOK / "{}-{}.log".format(LOG_HOOK, today)
    if situation == "read_only":
        log_file.parent.mkdir(parents=True)
        log_file.write_text("", encoding="utf-8")
        log_file.chmod(0o444)
    elif situation == "is_directory":
        log_file.mkdir(parents=True)
    elif situation == "root_read_only":
        logs.mkdir(parents=True)
        logs.chmod(0o555)


def _return(code):
    return code


def _log_then_return(code):
    logging.getLogger(LOG_HOOK).info("判定前的日誌")
    return code


def _log_then_exit(code):
    logging.getLogger(LOG_HOOK).info("判定前的日誌")
    sys.exit(code)


def _exit_without_log(code):
    sys.exit(code)


class TestUnwritableLog:
    """日誌寫入失敗時判定照原本結果，失敗只寫 stderr。"""

    @pytest.fixture
    def root(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hook_logging, "get_project_root", lambda: tmp_path)
        yield tmp_path
        logs = tmp_path / ".claude" / "hook-logs"
        if logs.is_dir():
            logs.chmod(0o755)  # 還原權限，讓 tmp_path 可清除

    def _run(self, main, code, fail_closed=False):
        try:
            return hook_logging.run_hook_safely(lambda: main(code), LOG_HOOK, fail_closed=fail_closed)
        except SystemExit as exc:
            return exc.code

    @pytest.mark.parametrize("fail_closed", [False, True])
    @pytest.mark.parametrize("code", [0, 2])
    @pytest.mark.parametrize("main", [_return, _log_then_return, _log_then_exit])
    @pytest.mark.parametrize("situation,message", [
        ("writable", None),
        ("read_only", "日誌寫入失敗"),
        ("is_directory", "日誌寫入失敗"),
        ("root_read_only", "liveness 訊號寫入失敗"),
    ])
    def test_verdict_survives_and_failure_is_visible(
        self, root, capsys, situation, message, main, code, fail_closed
    ):
        _prepare_log(root, situation)

        assert self._run(main, code, fail_closed) == code

        err = capsys.readouterr().err
        assert (message in err) if message else ("寫入失敗" not in err)

    @pytest.mark.parametrize("code", [0, 2])
    @pytest.mark.parametrize("situation", ["read_only", "is_directory", "root_read_only"])
    def test_exit_without_logging_keeps_verdict(self, root, situation, code):
        """run_hook_safely 的 SystemExit 分支不寫日誌；沒有寫入就沒有失敗訊息，只驗結束碼。"""
        _prepare_log(root, situation)

        assert self._run(_exit_without_log, code) == code

    @pytest.mark.parametrize("code", [0, 2])
    def test_flush_failure_on_close_does_not_raise(self, root, monkeypatch, capsys, code):
        """磁碟寫滿：寫入與關檔都失敗，主函式內重設 logger 會先關閉舊 handler。"""
        class FullDisk:
            def _fail(self, *_args):
                raise OSError(errno.ENOSPC, "No space left on device")

            write = flush = close = _fail

        monkeypatch.setattr(logging.FileHandler, "_open", lambda self: FullDisk())

        def main(exit_code):
            hook_logging.setup_hook_logging(LOG_HOOK).info("第一次")
            hook_logging.setup_hook_logging(LOG_HOOK).info("第二次")
            return exit_code

        assert self._run(main, code, fail_closed=True) == code
        assert "日誌寫入失敗" in capsys.readouterr().err

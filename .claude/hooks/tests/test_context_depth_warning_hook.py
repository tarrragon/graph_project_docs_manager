#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""context-depth-warning-hook.py 測試（0.20.0-W2-013、3.12.0-W1-897）

涵蓋：
  - transcript 解析：取最後一則 assistant entry 的 usage 三欄位合計
  - 門檻：環境變數 > context window 40% > 400K
  - 去重：每個 compact 週期一次，state 記 {session_id: true}
  - 不送：主控 session、自動壓縮開啟
  - 文字依是否持票分流
  - graceful exit 0：payload 缺欄位 / transcript 讀不到 / state IO 失敗皆 exit 0
  - --self-test 分支與內嵌 _self_test() 全通過

永遠 exit 0（提示性 hook，禁 exit 2 阻擋 Stop）。
"""

import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
HOOK_PATH = REPO_ROOT / ".claude" / "hooks" / "context-depth-warning-hook.py"


def _load_hook_module():
    """動態載入 Hook 模組（檔名含 `-` 不能用一般 import）。"""
    spec = importlib.util.spec_from_file_location("context_depth_warning_hook", HOOK_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def hook_mod():
    return _load_hook_module()


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """HOME 指向 tmp、移除 CLAUDE_PID／CLAUDE_PROJECT_DIR，使用者設定關閉自動壓縮。

    不隔離時，由主控 session 執行測試會被判為主控而沒有輸出。
    """
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(
        json.dumps({"autoCompactEnabled": False}), encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(home))
    for name in ("CLAUDE_PID", "CLAUDE_PROJECT_DIR", "CONTEXT_DEPTH_WARNING_THRESHOLD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CONTEXT_DEPTH_WARNING_STATE", str(tmp_path / "default-state.json"))
    monkeypatch.chdir(tmp_path)
    return home


def _write_transcript(tmp_path: Path, entries: list) -> Path:
    """寫 transcript JSONL，回傳路徑。"""
    p = tmp_path / "transcript.jsonl"
    with p.open("w", encoding="utf-8") as fh:
        for entry in entries:
            fh.write(json.dumps(entry) + "\n")
    return p


def _assistant_entry(cache_read: int, input_tokens: int = 0, cache_creation: int = 0) -> dict:
    """構造一則含 usage 三欄位的 assistant entry。"""
    return {
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": "ok"}],
            "usage": {
                "input_tokens": input_tokens,
                "cache_creation_input_tokens": cache_creation,
                "cache_read_input_tokens": cache_read,
            },
        }
    }


# ---------------------------------------------------------------------------
# transcript 解析
# ---------------------------------------------------------------------------


def test_read_last_cache_read_basic(hook_mod, tmp_path):
    """取最後一則 assistant entry 的 cache_read。"""
    p = _write_transcript(
        tmp_path,
        [_assistant_entry(10_000), _assistant_entry(200_000)],
    )
    assert hook_mod.read_last_total_context(str(p)) == 200_000


def test_read_last_cache_read_skips_non_assistant(hook_mod, tmp_path):
    """非 assistant entry 不影響取值；取最後一則 assistant。"""
    entries = [
        _assistant_entry(50_000),
        {"message": {"role": "user", "content": "hi"}},
    ]
    p = _write_transcript(tmp_path, entries)
    assert hook_mod.read_last_total_context(str(p)) == 50_000


def test_read_last_cache_read_missing_file(hook_mod):
    """transcript 檔不存在 → None。"""
    assert hook_mod.read_last_total_context("/nonexistent/transcript.jsonl") is None


def test_read_last_cache_read_no_usage(hook_mod, tmp_path):
    """assistant entry 無 usage → None。"""
    p = _write_transcript(
        tmp_path,
        [{"message": {"role": "assistant", "content": "ok"}}],
    )
    assert hook_mod.read_last_total_context(str(p)) is None


# ---------------------------------------------------------------------------
# 門檻與週期去重判定
# ---------------------------------------------------------------------------


def test_should_warn_below_threshold(hook_mod):
    assert hook_mod.should_warn(399_999, 400_000, already_warned=False) is False


def test_should_warn_at_threshold_first_time(hook_mod):
    assert hook_mod.should_warn(400_000, 400_000, already_warned=False) is True


@pytest.mark.parametrize("extra", [0, 50_000, 100_000])
def test_should_warn_once_per_cycle(hook_mod, extra):
    assert hook_mod.should_warn(400_000 + extra, 400_000, already_warned=True) is False


@pytest.mark.parametrize(
    "window, env_value, expected",
    [
        (1_000_000, None, 400_000),
        (200_000, None, 80_000),
        (None, None, 400_000),
        (1_000_000, "100000", 100_000),
        (200_000, "abc", 80_000),
        (True, None, 400_000),
        (0, None, 400_000),
    ],
)
def test_resolve_threshold(hook_mod, monkeypatch, window, env_value, expected):
    monkeypatch.setattr(hook_mod, "log", lambda _m: None)
    if env_value is not None:
        monkeypatch.setenv("CONTEXT_DEPTH_WARNING_THRESHOLD", env_value)
    payload = {} if window is None else {"context_window": {"context_window_size": window}}
    assert hook_mod.resolve_threshold(payload) == expected


# ---------------------------------------------------------------------------
# state 讀寫去重
# ---------------------------------------------------------------------------


def test_state_roundtrip(hook_mod, tmp_path):
    state_file = tmp_path / "state.json"
    assert hook_mod.load_state(state_file) == {}
    hook_mod.save_state(state_file, {"sess-1": True})
    assert hook_mod.load_state(state_file) == {"sess-1": True}


def test_load_state_corrupt_returns_empty(hook_mod, tmp_path):
    """state 檔損壞 → 回空 dict（graceful）。"""
    state_file = tmp_path / "state.json"
    state_file.write_text("not json", encoding="utf-8")
    assert hook_mod.load_state(state_file) == {}


# ---------------------------------------------------------------------------
# main graceful exit 0
# ---------------------------------------------------------------------------


def _run_hook(stdin_str: str, env=None):
    """以 subprocess 跑 hook，回傳 (returncode, stderr)。"""
    return _run_hook_full(stdin_str, env)[:2]


def _run_hook_full(stdin_str: str, env=None):
    """回傳 (returncode, stderr, stdout)。env 為額外環境變數。"""
    proc = subprocess.run(
        [sys.executable, str(HOOK_PATH)],
        input=stdin_str,
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
    )
    return proc.returncode, proc.stderr, proc.stdout


def test_main_empty_stdin_exits_0(hook_mod):
    rc, _ = _run_hook("")
    assert rc == 0


def test_main_invalid_json_exits_0(hook_mod):
    rc, _ = _run_hook("not json")
    assert rc == 0


def test_main_missing_transcript_path_exits_0(hook_mod):
    rc, _ = _run_hook(json.dumps({"session_id": "s1"}))
    assert rc == 0


def test_main_below_threshold_no_warning(hook_mod, tmp_path):
    p = _write_transcript(tmp_path, [_assistant_entry(10_000)])
    rc, stderr = _run_hook(
        json.dumps({"session_id": "s1", "transcript_path": str(p)})
    )
    assert rc == 0
    assert "context-depth-warning" not in stderr


def _payload(p, sid="sess-x"):
    return json.dumps({"session_id": sid, "transcript_path": str(p)})


def test_sum_of_three_usage_fields(hook_mod, tmp_path):
    """口徑為 input + cache_creation + cache_read 合計。"""
    p = _write_transcript(tmp_path, [_assistant_entry(300_000, 50_000, 60_000)])
    assert hook_mod.read_last_total_context(str(p)) == 410_000


def test_log_line_uses_total_field_name(hook_mod, tmp_path, monkeypatch):
    """日誌欄位名稱表達合計口徑：total=，不得沿用 cache_read=。"""
    p = _write_transcript(tmp_path, [_assistant_entry(300_000, 50_000, 60_000)])
    log_dir = tmp_path / "logs"
    monkeypatch.setattr(hook_mod, "LOG_DIR", log_dir)
    monkeypatch.setattr(hook_mod, "LOG_FILE", log_dir / "x.log")
    monkeypatch.setattr(sys, "stdin", io.StringIO(_payload(p)))
    assert hook_mod.main() == 0
    text = (log_dir / "x.log").read_text(encoding="utf-8")
    assert "total=410000" in text
    assert "cache_read=" not in text


def test_above_threshold_emits_additional_context(hook_mod, tmp_path):
    """400K 以上輸出 additionalContext JSON，含 K 數與 /compact。"""
    p = _write_transcript(tmp_path, [_assistant_entry(410_000)])
    state_file = tmp_path / "state.json"
    rc, _, out = _run_hook_full(
        _payload(p), {"CONTEXT_DEPTH_WARNING_STATE": str(state_file)}
    )
    assert rc == 0
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "410K" in ctx and "/compact" in ctx
    assert hook_mod.load_state(state_file) == {"sess-x": True}


def test_below_threshold_no_output(hook_mod, tmp_path):
    p = _write_transcript(tmp_path, [_assistant_entry(399_000)])
    rc, _, out = _run_hook_full(_payload(p))
    assert rc == 0
    assert out.strip() == ""


def test_same_cycle_not_repeated(hook_mod, tmp_path):
    p = _write_transcript(tmp_path, [_assistant_entry(410_000)])
    _, _, first = _run_hook_full(_payload(p))
    _, _, second = _run_hook_full(_payload(p))
    assert first.strip() != ""
    assert second.strip() == ""


def test_drop_below_threshold_resets_dedup(hook_mod, tmp_path):
    high = _write_transcript(tmp_path, [_assistant_entry(410_000)])
    _run_hook_full(_payload(high))
    low = _write_transcript(tmp_path, [_assistant_entry(50_000)])
    _run_hook_full(_payload(low))
    assert hook_mod.load_state(tmp_path / "default-state.json") == {}
    high = _write_transcript(tmp_path, [_assistant_entry(410_000)])
    _, _, again = _run_hook_full(_payload(high))
    assert again.strip() != ""


def test_env_override_threshold(hook_mod, tmp_path):
    p = _write_transcript(tmp_path, [_assistant_entry(120_000)])
    env = {"CONTEXT_DEPTH_WARNING_THRESHOLD": "100000"}
    _, _, out = _run_hook_full(_payload(p), env)
    assert "120K" in json.loads(out)["hookSpecificOutput"]["additionalContext"]


# ---------------------------------------------------------------------------
# 週期去重與 window 換算（端對端）
# ---------------------------------------------------------------------------


def _fire(tmp_path, tokens, **extra):
    """跑一次 hook，回傳 additionalContext；無輸出回空字串。"""
    p = _write_transcript(tmp_path, [_assistant_entry(tokens)])
    payload = {"session_id": "sess-x", "transcript_path": str(p), **extra}
    rc, _, out = _run_hook_full(json.dumps(payload))
    assert rc == 0
    if not out.strip():
        return ""
    return json.loads(out)["hookSpecificOutput"]["additionalContext"]


def test_growth_within_cycle_not_repeated(hook_mod, tmp_path):
    assert _fire(tmp_path, 410_000)
    assert _fire(tmp_path, 460_000) == ""
    assert _fire(tmp_path, 510_000) == ""


def test_legacy_int_state_counts_as_warned(hook_mod, tmp_path):
    hook_mod.save_state(tmp_path / "default-state.json", {"sess-x": 8})
    assert _fire(tmp_path, 510_000) == ""


def test_window_percent_end_to_end(hook_mod, tmp_path):
    ctx = _fire(tmp_path, 90_000, context_window={"context_window_size": 200_000})
    assert "90K" in ctx and "占 context window 45%" in ctx and "門檻 80K" in ctx


# ---------------------------------------------------------------------------
# 主控 session
# ---------------------------------------------------------------------------


def _write_session_file(home: Path, sid: str, name: str) -> None:
    """寫一份存活的 session 檔（pid 用測試行程本身）。"""
    lstart = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(os.getpid())],
        capture_output=True,
        text=True,
        env={"TZ": "UTC", "LC_ALL": "C", "PATH": os.environ["PATH"]},
    ).stdout.strip()
    sessions = home / ".claude" / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / f"{os.getpid()}.json").write_text(
        json.dumps({"sessionId": sid, "name": name, "pid": os.getpid(), "procStart": lstart}),
        encoding="utf-8",
    )


@pytest.mark.parametrize("name, warned", [("主控", False), ("實作線", True)])
def test_master_session_not_warned(hook_mod, tmp_path, isolated_env, name, warned):
    _write_session_file(isolated_env, "sess-x", name)
    assert bool(_fire(tmp_path, 410_000)) is warned
    assert hook_mod.load_state(tmp_path / "default-state.json") == {"sess-x": True}


def test_session_name_failure_still_warns(hook_mod, monkeypatch, capsys):
    def boom(_sid):
        raise RuntimeError("boom")

    fake = type(sys)("master_resume_hint")
    fake.MASTER_NAME = "主控"
    fake.session_name = boom
    monkeypatch.setitem(sys.modules, "master_resume_hint", fake)
    monkeypatch.setattr(hook_mod, "log", lambda _m: None)
    assert hook_mod.is_master_session("sess-x") is False
    assert "boom" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 自動壓縮判定
# ---------------------------------------------------------------------------


def _fake_ps(hook_mod, monkeypatch, args_line=None, error=None):
    def run(cmd, **kwargs):
        assert cmd == ["ps", "-ww", "-o", "args=", "-p", "4242"]
        assert kwargs["timeout"] == 2
        if error:
            raise error
        return subprocess.CompletedProcess(cmd, 0, stdout=args_line + "\n", stderr="")

    monkeypatch.setenv("CLAUDE_PID", "4242")
    monkeypatch.setattr(hook_mod.subprocess, "run", run)
    monkeypatch.setattr(hook_mod, "log", lambda _m: None)


def _user_settings(home, value):
    path = home / ".claude" / "settings.json"
    if value is None:
        path.unlink()
    else:
        path.write_text(json.dumps({"autoCompactEnabled": value}), encoding="utf-8")


@pytest.mark.parametrize(
    "args_line",
    [
        'claude --settings {"autoCompactEnabled":true} -p hi',
        'claude --settings={"autoCompactEnabled": true}',
    ],
)
def test_auto_compact_inline_json(hook_mod, monkeypatch, args_line):
    _fake_ps(hook_mod, monkeypatch, args_line)
    assert hook_mod.auto_compact_enabled() is True


def test_auto_compact_settings_path(hook_mod, monkeypatch, tmp_path):
    path = tmp_path / "s.json"
    path.write_text('{"autoCompactEnabled": true}', encoding="utf-8")
    _fake_ps(hook_mod, monkeypatch, f"claude --autocompact 400k --settings {path} -p hi")
    assert hook_mod.auto_compact_enabled() is True


def test_auto_compact_command_line_beats_file(hook_mod, monkeypatch, isolated_env):
    _user_settings(isolated_env, True)
    _fake_ps(hook_mod, monkeypatch, 'claude --settings {"autoCompactEnabled":false}')
    assert hook_mod.auto_compact_enabled() is False


@pytest.mark.parametrize("value", [True, False, None])
def test_auto_compact_user_settings(hook_mod, isolated_env, value):
    _user_settings(isolated_env, value)
    assert hook_mod.auto_compact_enabled() is value


def test_auto_compact_project_file_order(hook_mod, monkeypatch, tmp_path):
    project = tmp_path / "proj" / ".claude"
    project.mkdir(parents=True)
    (project / "settings.json").write_text('{"autoCompactEnabled": false}', encoding="utf-8")
    (project / "settings.local.json").write_text('{"autoCompactEnabled": true}', encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project.parent))
    assert hook_mod.auto_compact_enabled() is True


def test_auto_compact_dot_claude_json(hook_mod, isolated_env):
    _user_settings(isolated_env, None)
    (isolated_env / ".claude.json").write_text('{"autoCompactEnabled": true}', encoding="utf-8")
    assert hook_mod.auto_compact_enabled() is True


def test_auto_compact_without_home_env_uses_path_home(hook_mod, monkeypatch, tmp_path):
    """Windows 通常沒有 HOME：使用者層設定檔以 Path.home() 定位。"""
    fake_home = tmp_path / "winhome"
    (fake_home / ".claude").mkdir(parents=True)
    (fake_home / ".claude" / "settings.json").write_text(
        '{"autoCompactEnabled": true}', encoding="utf-8"
    )
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setattr(hook_mod.Path, "home", classmethod(lambda cls: fake_home))
    assert hook_mod.auto_compact_enabled() is True


def test_auto_compact_path_home_failure_still_warns(hook_mod, monkeypatch, tmp_path, capsys):
    def no_home(cls):
        raise RuntimeError("Could not determine home directory")

    messages = []
    monkeypatch.setattr(hook_mod.Path, "home", classmethod(no_home))
    monkeypatch.setattr(hook_mod, "log", messages.append)
    assert hook_mod.auto_compact_enabled() is None
    assert any("Could not determine home directory" in m for m in messages)

    p = _write_transcript(tmp_path, [_assistant_entry(410_000)])
    monkeypatch.setattr(sys, "stdin", io.StringIO(_payload(p)))
    assert hook_mod.main() == 0
    assert "context-depth-warning" in capsys.readouterr().out


@pytest.mark.parametrize(
    "args_line, error",
    [
        (None, subprocess.TimeoutExpired("ps", 2)),
        (None, OSError("no ps")),
        ("claude --settings {broken", None),
        ("claude --settings /no/such/file.json", None),
        ("claude --setting-sources user", None),
    ],
)
def test_auto_compact_command_line_failure_falls_back(
    hook_mod, monkeypatch, isolated_env, args_line, error
):
    _user_settings(isolated_env, True)
    _fake_ps(hook_mod, monkeypatch, args_line, error)
    assert hook_mod.auto_compact_enabled() is True


@pytest.mark.parametrize("value, warned", [(True, False), (False, True), (None, True)])
def test_auto_compact_end_to_end(hook_mod, tmp_path, isolated_env, value, warned):
    _user_settings(isolated_env, value)
    assert bool(_fire(tmp_path, 410_000)) is warned
    assert hook_mod.load_state(tmp_path / "default-state.json") == {"sess-x": True}


# ---------------------------------------------------------------------------
# 持票分流
# ---------------------------------------------------------------------------


def _write_registry(tmp_path, content: str) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".git" / "pm-registry.json").write_text(content, encoding="utf-8")


def _registry(tickets) -> str:
    return json.dumps({"schema_version": 2, "sessions": {"sess-x": {"tickets": tickets}}})


@pytest.mark.parametrize(
    "content, has_ticket",
    [
        (_registry(["1.0.0-W1-001"]), True),
        (_registry([]), False),
        ('{"schema_version": 2, "sessions": {}}', True),
        ("not json", True),
        (None, True),
    ],
)
def test_text_depends_on_ticket(hook_mod, tmp_path, content, has_ticket):
    if content is not None:
        _write_registry(tmp_path, content)
    ctx = _fire(tmp_path, 410_000)
    assert "input + cache_creation + cache_read" in ctx and "門檻 400K" in ctx
    assert "/clear" not in ctx
    assert ("/compact" in ctx) is has_ticket
    assert ("關閉" in ctx) is not has_ticket


# ---------------------------------------------------------------------------
# 內嵌 self-test
# ---------------------------------------------------------------------------


def test_embedded_self_test_passes(hook_mod):
    assert hook_mod._self_test() == []


def test_self_test_cli_exit_0():
    proc = subprocess.run(
        [sys.executable, str(HOOK_PATH), "--self-test"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0

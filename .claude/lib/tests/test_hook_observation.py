"""hook 每日訊號與會擋計數、只記錄觀察模式（3.12.0-W1-002）

守衛測試只把輸入餵給測試用的 main 函式，不執行任何命令。
所有計數與日誌寫入 tmp_path。
"""

import ast
import importlib.util
import io
import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from lib import denial_hint, hook_logging, hook_observation
from lib.hook_io import emit_hook_output, generate_hook_output
from lib.hook_logging import run_hook_safely, setup_hook_logging

CLAUDE_DIR = Path(__file__).resolve().parents[2]
GUARD = "obs-test-guard"
TODAY = datetime.now().strftime("%Y%m%d")


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.delenv("HOOK_LIVENESS_TEST_RUN", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "obs-session")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("HOOK_TEST_ISOLATION", "1")
    monkeypatch.setattr(hook_observation, "CONFIG_PATH", tmp_path / "hook-observation.json")


def _observe(tmp_path, *names):
    (tmp_path / "hook-observation.json").write_text(
        json.dumps({"observe": list(names)}), encoding="utf-8")


def _exit_2():
    sys.stderr.write("擋下原因\n")
    return 2


def _deny_json():
    emit_hook_output("PreToolUse", permission_decision="deny", permission_decision_reason="理由")
    return 0


def _sys_exit_2():
    sys.stderr.write("擋下原因\n")
    sys.exit(2)


BLOCKING = [_exit_2, _deny_json, _sys_exit_2]


def _context_only():
    emit_hook_output("PostToolUse", additional_context="提醒文字")
    return 0


def _run(tmp_path, main, name=GUARD, **kwargs):
    try:
        return run_hook_safely(main, name, project_root=tmp_path, **kwargs)
    except SystemExit as e:
        return e.code


def _counts(tmp_path, name=GUARD):
    """回傳 [訊號, 會擋, 觀察中會擋]"""
    return hook_observation.summarize(tmp_path, TODAY, TODAY).get((TODAY, name), [0, 0, 0])


def _log_text(tmp_path, name=GUARD):
    files = (tmp_path / ".claude" / "hook-logs" / name).glob("*.log")
    return "".join(f.read_text(encoding="utf-8") for f in files)


@pytest.mark.parametrize("main", BLOCKING, ids=["exit2", "deny-json", "sys-exit-2"])
def test_observed_guard_does_not_block_and_counts(tmp_path, capsys, main):
    _observe(tmp_path, GUARD)
    assert _run(tmp_path, main) == 0
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")
    assert _counts(tmp_path) == [1, 1, 1]
    assert "觀察模式未輸出（would_block=True）" in _log_text(tmp_path)


@pytest.mark.parametrize("main", BLOCKING, ids=["exit2", "deny-json", "sys-exit-2"])
def test_unlisted_guard_still_blocks(tmp_path, capsys, main):
    """正向對照：名單外同一輸入照擋。"""
    _observe(tmp_path, "some-other-hook")
    code = _run(tmp_path, main)
    captured = capsys.readouterr()
    assert code == 2 or '"permissionDecision": "deny"' in captured.out
    assert _counts(tmp_path) == [1, 1, 0]


def test_dispatcher_cannot_be_observed(tmp_path, capsys):
    """分派器列入名單會一次放掉所有成員守衛，故不受名單影響。"""
    _observe(tmp_path, denial_hint.DISPATCHER_HOOK_NAME)
    assert _run(tmp_path, _exit_2, name=denial_hint.DISPATCHER_HOOK_NAME) == 2
    assert "擋下原因" in capsys.readouterr().err


def test_context_only_is_signal_not_block(tmp_path, capsys):
    _observe(tmp_path, GUARD)
    assert _run(tmp_path, _context_only) == 0
    assert capsys.readouterr().out == ""
    assert _counts(tmp_path) == [1, 0, 0]
    assert "would_block=False" in _log_text(tmp_path)


@pytest.mark.parametrize("code, stdout, expected", [
    (0, '{"decision": "block"}', (True, True)),
    (0, '{"decision": "deny"}', (True, True)),
    (0, '{"systemMessage": "m"}', (True, False)),
    (0, '{"hookSpecificOutput": {"permissionDecision": "ask"}}', (True, False)),
    (0, "純文字提醒", (True, False)),
    (0, '["非物件"]', (True, False)),
    (0, '{"suppressOutput": true}', (False, False)),
    (0, '{"hookSpecificOutput": {"permissionDecision": "allow"}}', (False, False)),
    (0, "  \n", (False, False)),
    (1, "", (False, False)),
])
def test_classify(code, stdout, expected):
    assert hook_observation.classify(code, stdout) == expected


def test_silent_hook_is_not_recorded(tmp_path):
    assert _run(tmp_path, lambda: 0) == 0
    assert not (tmp_path / ".claude" / "hook-logs" / "_counts").exists()


def test_observed_no_signal_replays_stderr(tmp_path, capsys):
    def main():
        sys.stderr.write("缺 session_id\n")
        return 0

    _observe(tmp_path, GUARD)
    assert _run(tmp_path, main) == 0
    assert capsys.readouterr().err == "缺 session_id\n"


@pytest.mark.parametrize("content", [None, "{broken", '{"observe": "obs-test-guard"}',
                                     '{"observe": [1]}', "{}", "[]"],
                         ids=["absent", "broken", "not-list", "not-str", "no-key", "non-dict"])
def test_unreadable_list_guard_still_blocks(tmp_path, capsys, content):
    if content is not None:
        (tmp_path / "hook-observation.json").write_text(content, encoding="utf-8")
    assert _run(tmp_path, _exit_2) == 2
    err = capsys.readouterr().err
    assert "擋下原因" in err
    assert ("[hook-observation] 觀察名單讀取失敗" in err) == (content is not None)


@pytest.mark.parametrize("main", BLOCKING + [_context_only, lambda: 0, lambda: 1],
                         ids=["exit2", "deny-json", "sys-exit-2", "context", "silent", "exit1"])
def test_empty_list_output_identical_to_plain_call(tmp_path, capsys, main):
    """名單為空時 stdout、stderr、結束碼與沒有本功能時相同。"""
    try:
        plain_code = main()
    except SystemExit as e:
        plain_code = e.code
    plain = capsys.readouterr()

    _observe(tmp_path)
    code = _run(tmp_path, main)
    got = capsys.readouterr()

    assert (code, got.out, got.err) == (plain_code, plain.out, plain.err)


def test_fail_closed_exception_stays_2_and_not_counted(tmp_path, capsys):
    def main():
        setup_hook_logging(GUARD, project_root=tmp_path)  # hook 常在 main 內再建一次 logger
        print("部分輸出")
        raise RuntimeError("boom")

    _observe(tmp_path, GUARD)
    assert _run(tmp_path, main, fail_closed=True) == 2
    captured = capsys.readouterr()
    assert "部分輸出" in captured.out
    assert "[Hook Error]" in captured.err
    assert _counts(tmp_path) == [0, 0, 0]
    assert "boom" in _log_text(tmp_path)


def test_logger_created_inside_capture_still_reaches_stderr_afterwards(tmp_path, capsys):
    """main 內建立的 stderr handler 綁到攔截器；離開後仍須寫得出去。"""
    holder = {}

    def main():
        holder["logger"] = setup_hook_logging(GUARD, project_root=tmp_path)
        return 0

    _observe(tmp_path, GUARD)
    _run(tmp_path, main)
    capsys.readouterr()
    holder["logger"].critical("事後訊息")
    assert "事後訊息" in capsys.readouterr().err


def test_observed_deny_does_not_consume_denial_hint(tmp_path, capsys):
    """分派器同程序：被觀察守衛的 deny 不得用掉下一支守衛的提醒。"""
    denial_hint.note_event({"hook_event_name": "PreToolUse", "tool_use_id": "obs-hint-1"})
    _observe(tmp_path, GUARD)
    _run(tmp_path, _deny_json)
    capsys.readouterr()
    _run(tmp_path, _deny_json, name="obs-other-guard")
    assert denial_hint.DENIAL_HINT[:8] in capsys.readouterr().out


def test_counts_kept_90_days_and_older_removed(tmp_path):
    counts_dir = tmp_path / ".claude" / "hook-logs" / "_counts"
    counts_dir.mkdir(parents=True)
    dates = {}
    for age in (30, 91):
        day = (datetime.now() - timedelta(days=age)).strftime("%Y%m%d")
        dates[age] = day
        line = {"ts": "x", "hook": GUARD, "session_id": "s", "would_block": True, "observed": False}
        (counts_dir / "counts-{}.jsonl".format(day)).write_text(
            json.dumps(line) + "\n壞行\n", encoding="utf-8")

    _run(tmp_path, _exit_2)

    kept = hook_observation.summarize(tmp_path, dates[30], dates[30])
    assert kept == {(dates[30], GUARD): [1, 1, 0]}
    assert not (counts_dir / "counts-{}.jsonl".format(dates[91])).exists()


def test_summarize_skips_test_and_smoke_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("HOOK_LIVENESS_TEST_RUN", "t1")
    _run(tmp_path, _exit_2)
    monkeypatch.delenv("HOOK_LIVENESS_TEST_RUN")
    log_root = tmp_path
    hook_observation.record(log_root, GUARD, "_smoke_test", True, True, False)
    assert hook_observation.summarize(log_root, TODAY, TODAY) == {}


def test_counts_write_failure_keeps_verdict(tmp_path, capsys):
    hook_logs = tmp_path / ".claude" / "hook-logs"
    hook_logs.mkdir(parents=True)
    (hook_logs / "_counts").write_text("擋住目錄建立", encoding="utf-8")
    assert _run(tmp_path, _exit_2) == 2
    assert "[hook-observation]" in capsys.readouterr().err


# --- 出貨名單不得含 fail_closed 守衛 ---

SHIPPED_CONFIG = CLAUDE_DIR / "config" / "hook-observation.json"

_spec = importlib.util.spec_from_file_location(
    "obs_test_dispatcher", CLAUDE_DIR / "hooks" / "hook-dispatcher.py")
dispatcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dispatcher)


def _hook_files():
    found = list((CLAUDE_DIR / "hooks").rglob("*.py"))
    found += (CLAUDE_DIR / "skills").glob("*/hooks/**/*.py")
    return [p for p in found
            if not {"archived", "tests", ".venv"} & set(p.relative_to(CLAUDE_DIR).parts)
            and not p.name.startswith("test_")]


def _entry_calls(path):
    """回傳 [(名稱或 None, 是否宣告 fail_closed)]，每個 run_hook_safely 呼叫一筆。

    名稱只解字串字面與模組層字串常數；解不出為 None。fail_closed 除字面 False 外
    （True、常數、第三個位置引數、**kwargs）都視為宣告。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    constants = {}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Constant):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            constants.update({t.id: node.value.value for t in targets if isinstance(t, ast.Name)})
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if getattr(node.func, "id", getattr(node.func, "attr", None)) != "run_hook_safely":
            continue
        keywords = {k.arg: k.value for k in node.keywords}
        name_node = node.args[1] if len(node.args) > 1 else keywords.get("hook_name")
        if isinstance(name_node, ast.Constant):
            name = name_node.value
        else:
            name = constants.get(getattr(name_node, "id", None))
        declared = [v for k, v in keywords.items() if k in ("fail_closed", None)]
        declared += node.args[2:3]
        fail_closed = any(not (isinstance(v, ast.Constant) and v.value is False) for v in declared)
        calls.append((name, fail_closed))
    return calls


def _observation_violations(config_path, hook_files):
    """回傳違規訊息清單。名單讀不到或格式錯誤時拋例外（不可當成空名單）。"""
    names = json.loads(config_path.read_text(encoding="utf-8"))["observe"]
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ValueError("observe 不是字串清單: {!r}".format(names))
    known, problems = {}, []
    for path in hook_files:
        # 分派器的判定與 AST 判定取聯集：任一認出即算宣告
        by_dispatcher = dispatcher.is_fail_closed(path)
        for name, by_ast in _entry_calls(path):
            fail_closed = by_dispatcher or by_ast
            if name is None:
                if fail_closed:
                    problems.append("fail_closed 守衛的名稱解不出來: {}".format(path.name))
                continue
            known[name] = known.get(name, False) or fail_closed
    for name in names:
        if name not in known:
            problems.append("名單內名稱對不到任何 hook: {}".format(name))
        elif known[name]:
            problems.append("名單內是 fail_closed 守衛: {}".format(name))
    return problems


def _config(tmp_path, content):
    path = tmp_path / "shipped.json"
    path.write_text(content, encoding="utf-8")
    return path


def test_shipped_list_has_no_fail_closed_guard():
    assert _observation_violations(SHIPPED_CONFIG, _hook_files()) == []


def test_check_reports_real_guard_and_unknown_name(tmp_path):
    config = _config(tmp_path, json.dumps({"observe": ["workspace-wipe-guard", "no-such-hook"]}))
    assert _observation_violations(config, _hook_files()) == [
        "名單內是 fail_closed 守衛: workspace-wipe-guard",
        "名單內名稱對不到任何 hook: no-such-hook",
    ]


@pytest.mark.parametrize("source", [
    'run_hook_safely(main, "g", project_root=Path(x), fail_closed=True)',
    'NAME = "g"\nrun_hook_safely(main, NAME, fail_closed=True)',
    'FC = True\nrun_hook_safely(main, "g", fail_closed=FC)',
    'run_hook_safely(main, "g", True)',
    'run_hook_safely(main, "g", **options)',
], ids=["parens", "constant-name", "constant-flag", "positional", "kwargs"])
def test_check_sees_forms_the_dispatcher_pattern_misses(tmp_path, source):
    hook = tmp_path / "g-hook.py"
    hook.write_text(source + "\n", encoding="utf-8")
    config = _config(tmp_path, '{"observe": ["g"]}')
    assert _observation_violations(config, [hook]) == ["名單內是 fail_closed 守衛: g"]


def test_check_reports_guard_with_unresolvable_name(tmp_path):
    hook = tmp_path / "g-hook.py"
    hook.write_text("run_hook_safely(main, make_name(), fail_closed=True)\n", encoding="utf-8")
    config = _config(tmp_path, '{"observe": []}')
    assert _observation_violations(config, [hook]) == ["fail_closed 守衛的名稱解不出來: g-hook.py"]


@pytest.mark.parametrize("content", [None, "{broken", "{}", "[]", '{"observe": "g"}',
                                     '{"observe": [1]}'],
                         ids=["absent", "broken", "no-key", "non-dict", "not-list", "not-str"])
def test_check_fails_on_unreadable_list(tmp_path, content):
    path = tmp_path / "shipped.json" if content is None else _config(tmp_path, content)
    with pytest.raises((OSError, ValueError, KeyError, TypeError)):
        _observation_violations(path, [])


# --- 名單外行為與沒有本功能時相同 ---

def _catches_bad_write():
    try:
        sys.stdout.write(b"x")
    except TypeError:
        return 2
    return 0


def _catches_bad_writelines():
    try:
        sys.stdout.writelines(["a\n", 3])
    except TypeError:
        return 2
    return 0


@pytest.mark.parametrize("main", [_catches_bad_write, _catches_bad_writelines],
                         ids=["write", "writelines"])
def test_non_str_write_raises_in_place_and_keeps_exit_2(tmp_path, capsys, main):
    assert _run(tmp_path, main) == 2
    assert "[Hook Error]" not in capsys.readouterr().err


def test_non_str_write_in_observed_guard_still_raises(tmp_path):
    _observe(tmp_path, GUARD)
    assert _run(tmp_path, _catches_bad_write) == 0
    assert _counts(tmp_path) == [1, 1, 1]


@pytest.mark.parametrize("make", [
    lambda: io.StringIO(),
    lambda: io.TextIOWrapper(io.BytesIO(), encoding="utf-8"),
    lambda: None,
], ids=["stringio", "wrapper", "none"])
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_stream_replaced_by_main_is_kept(tmp_path, monkeypatch, make, stream):
    monkeypatch.setattr(sys, stream, getattr(sys, stream))  # 測試後還原
    replacement = make()

    def main():
        setattr(sys, stream, replacement)
        return 0

    _observe(tmp_path, GUARD)  # 觀察中才會代理 stderr
    assert _run(tmp_path, main) == 0
    assert getattr(sys, stream) is replacement


def test_absent_stdout_is_not_wrapped(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)

    def main():
        print("無處可寫")
        return 2

    assert _run(tmp_path, main) == 2


def test_with_statement_behaves_like_original_stream(tmp_path, monkeypatch):
    target = io.StringIO()
    monkeypatch.setattr(sys, "stdout", target)

    def main():
        with sys.stdout as f:
            f.write("A\n")
        return 0 if target.closed else 1

    assert _run(tmp_path, main) == 0


def test_deeply_nested_output_is_plain_text(tmp_path):
    assert hook_observation.classify(0, "[" * 200000) == (True, False)


def test_deeply_nested_config_guard_still_blocks(tmp_path, capsys):
    (tmp_path / "hook-observation.json").write_text("[" * 200000, encoding="utf-8")
    assert _run(tmp_path, _exit_2) == 2
    assert "觀察名單讀取失敗" in capsys.readouterr().err


@pytest.mark.parametrize("listed", [False, True], ids=["unlisted", "observed"])
def test_recording_failure_with_broken_logger_keeps_verdict(tmp_path, monkeypatch, capsys, listed):
    """計數失敗、連寫失敗訊息的日誌也拋例外時，結束碼不受影響。"""
    def boom(*args, **kwargs):
        raise OSError("日誌不可寫")

    monkeypatch.setattr(hook_logging, "classify", boom)
    monkeypatch.setattr(logging.Logger, "critical", boom)
    _observe(tmp_path, GUARD if listed else "other")
    assert _run(tmp_path, _exit_2) == (0 if listed else 2)
    assert "計數失敗" in capsys.readouterr().err


def test_cli_query(tmp_path):
    hook_observation.record(tmp_path, GUARD, "s", True, True, True)
    script = CLAUDE_DIR / "lib" / "hook_observation.py"
    result = subprocess.run(
        [sys.executable, str(script), "--since", TODAY, "--until", TODAY, "--hook", GUARD],
        capture_output=True, text=True, timeout=60,
        env=dict(os.environ, HOOK_TEST_ISOLATION="1", CLAUDE_PROJECT_DIR=str(tmp_path)),
        cwd=str(tmp_path))
    assert result.returncode == 0, result.stderr
    assert "\t".join([TODAY, GUARD, "1", "1", "1"]) in result.stdout

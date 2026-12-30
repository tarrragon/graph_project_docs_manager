"""代理人跑出失敗的測試時，post-test-hook 把紅燈輸出寫入該票 Test Results。

寫入以替身取代 ticket CLI：替身把內容接到票面，之後以分析先行檢查點的真實判定驗證效果。
"""
import importlib.util
import json
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib import dispatch_tracker, red_run_recorder

HOOKS = Path(__file__).resolve().parent.parent
AGENT = "a1b2c3d4e5f60718"
TID = "9.9.0-W1-001"
PLACEHOLDER = "<!-- 必填：測試執行指令、通過數/失敗數或 commit SHA -->"
RED = "tests/test_foo.py F\n## Solution\n- [x] 假勾選\n1 failed, 3 passed in 0.12s"
GREEN = "4 passed in 0.10s"
COMMAND = "uv run pytest tests/test_foo.py"


def _load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_") + "_red", HOOKS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


post_test = _load("post-test-hook")
checkpoint = _load("analysis-before-edit-checkpoint-hook")


@pytest.fixture
def env(tmp_path, monkeypatch):
    """in_progress 的實作票一張、對應的派發紀錄，與把內容接到票面的 CLI 替身。"""
    ticket = tmp_path / f"docs/work-logs/v9/v9.9/v9.9.0/tickets/{TID}.md"
    ticket.parent.mkdir(parents=True)
    (tmp_path / ".claude").mkdir()
    calls = []

    def write(results=PLACEHOLDER, acceptance="[ ] 測試全綠", ticket_type="IMP"):
        ticket.write_text(
            f"---\nid: {TID}\ntype: {ticket_type}\nstatus: in_progress\nversion: 9.9.0\n"
            f"acceptance:\n- '{acceptance}'\n---\n\n# Execution Log\n\n## Problem Analysis\n\n已分析。\n\n"
            f"---\n\n## Test Results\n\n{results}\n\n---\n\n## Completion Info\n",
            encoding="utf-8")

    def map_agent(ticket_id=TID, agent_id=AGENT):
        (tmp_path / ".claude/dispatch-active.json").write_text(json.dumps({"dispatches": [{
            "agent_id": agent_id, "agent_handle": "", "ticket_id": ticket_id}]}), encoding="utf-8")
        dispatch_tracker.reset_cache()

    def fake_cli(argv, **kwargs):
        calls.append((argv, kwargs.get("cwd")))
        text = ticket.read_text(encoding="utf-8")
        ticket.write_text(text.replace("\n\n---\n\n## Completion", f"\n\n{argv[-1]}\n\n---\n\n## Completion"),
                          encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(red_run_recorder.subprocess, "run", fake_cli)
    monkeypatch.setattr(post_test, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(post_test, "get_shared_state_root", lambda root=None: tmp_path)
    monkeypatch.setattr(post_test, "setup_hook_logging", lambda name: logging.getLogger("red-run"))
    write()
    map_agent()
    return SimpleNamespace(root=tmp_path, ticket=ticket, calls=calls, write=write, map_agent=map_agent)


def _payload(output=RED, *, failed=True, command=COMMAND, agent=AGENT, **tool_input):
    payload = {"tool_name": "Bash", "tool_input": {"command": command, **tool_input}}
    if failed:
        payload.update(hook_event_name="PostToolUseFailure", error=f"Exit code 1\n{output}")
    else:
        payload.update(hook_event_name="PostToolUse", tool_response={"stdout": output, "stderr": ""})
    if agent:
        payload["agent_id"] = agent
    return payload


def _run(monkeypatch, capsys, payload):
    monkeypatch.setattr(post_test, "read_json_from_stdin", lambda logger: payload)
    assert post_test.main() == 0
    return capsys.readouterr()


def _edit_decision(env):
    payload = {"tool_name": "Edit", "agent_id": AGENT,
               "tool_input": {"file_path": str(env.root / "src/foo.py")}}
    # tmp_path 可能落在檢查點排除的 /tmp 之下，改用專案外的固定路徑
    payload["tool_input"]["file_path"] = "/repo/src/foo.py"
    return checkpoint.evaluate(payload, env.root, logging.getLogger("red-run"))


def test_red_run_is_written_and_checkpoint_opens(env, monkeypatch, capsys):
    assert _edit_decision(env)[0] == "deny"
    captured = _run(monkeypatch, capsys, _payload())
    assert captured.out == ""
    text = env.ticket.read_text(encoding="utf-8")
    assert "### 紅燈輸出（程式寫入）" in text
    assert "測試工具：pytest" in text
    assert "    tests/test_foo.py\n" in text
    assert COMMAND not in text
    assert "結束碼：1" in text
    assert "    1 failed, 3 passed in 0.12s" in text
    assert "\n## Solution" not in text and "\n- [x] 假勾選" not in text
    assert _edit_decision(env) == (None, None)
    argv, cwd = env.calls[0]
    assert argv[:6] == ["ticket", "track", "append-log", TID, "--section", "Test Results"]
    assert cwd == str(env.root)


def test_piped_red_run_with_zero_exit_code_is_written(env, monkeypatch, capsys):
    _run(monkeypatch, capsys, _payload(failed=False, command=COMMAND + " 2>&1 | tail -20"))
    assert "結束碼：0（命令經管線" in env.ticket.read_text(encoding="utf-8")


@pytest.mark.parametrize("payload", [
    _payload(GREEN, failed=False),
    _payload("bash: pytest: command not found"),
    _payload(command="echo '1 failed'"),
    _payload(run_in_background=True),
    _payload(agent=None),
], ids=["green", "command-missing", "not-a-test", "background", "main-thread"])
def test_not_written_and_checkpoint_still_denies(env, monkeypatch, capsys, payload):
    """對照：沒有紅燈時不寫，檢查點維持擋下。"""
    _run(monkeypatch, capsys, payload)
    assert env.calls == []
    assert _edit_decision(env)[0] == "deny"


@pytest.mark.parametrize("ticket", [
    {"results": "紅燈：1 failed"},
    {"acceptance": "[ ] 行為正確"},
    {"ticket_type": "DOC"},
], ids=["already-filled", "no-test-acceptance", "doc"])
def test_ticket_not_needing_red_run_is_untouched(env, monkeypatch, capsys, ticket):
    env.write(**ticket)
    before = env.ticket.read_text(encoding="utf-8")
    _run(monkeypatch, capsys, _payload())
    assert env.calls == []
    assert env.ticket.read_text(encoding="utf-8") == before


def test_second_red_run_is_not_appended(env, monkeypatch, capsys):
    _run(monkeypatch, capsys, _payload())
    _run(monkeypatch, capsys, _payload())
    assert len(env.calls) == 1


@pytest.mark.parametrize("mapping,reason", [
    ({"agent_id": "azzz"}, "查不到對應的票"),
    ({"ticket_id": ""}, "查不到對應的票"),
    ({"ticket_id": "9.9.0-W1-404"}, "找不到票面"),
])
def test_unknown_ticket_is_logged_not_written(env, monkeypatch, capsys, caplog, mapping, reason):
    env.map_agent(**mapping)
    with caplog.at_level(logging.INFO):
        _run(monkeypatch, capsys, _payload())
    assert env.calls == []
    assert reason in caplog.text


@pytest.mark.parametrize("failure", [
    lambda *a, **k: SimpleNamespace(returncode=2, stdout="", stderr="status 不是 in_progress"),
    lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("ticket")),
    lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("ticket", 20)),
], ids=["cli-refused", "cli-missing", "timeout"])
def test_cli_failure_is_visible_and_harmless(env, monkeypatch, capsys, failure):
    monkeypatch.setattr(red_run_recorder.subprocess, "run", failure)
    captured = _run(monkeypatch, capsys, _payload())
    assert "紅燈輸出寫入" in captured.err
    assert captured.out == ""


def test_concluded_ticket_dispatch_is_not_written(env, monkeypatch, capsys, caplog):
    """票結案後回合中的代理人仍保留派發紀錄（ticket_concluded_at）：不寫進已結案的票。"""
    dispatch_tracker.conclude_ticket_dispatches(env.root, TID)
    entry = dispatch_tracker.find_dispatch_by_agent_id(env.root, AGENT)
    assert entry and entry["ticket_concluded_at"]
    with caplog.at_level(logging.INFO):
        _run(monkeypatch, capsys, _payload())
    assert env.calls == []
    assert "已結案" in caplog.text


def test_secrets_and_home_paths_never_reach_ticket_argv_or_log(env, monkeypatch, capsys, caplog):
    """命令、選項值、例外訊息、assert、參數化測試名的假密鑰與家目錄路徑都不寫出。"""
    command = (
        "TOKEN=FAKESECRET-env uv run pytest -k FAKESECRET-opt --deselect tests/test_FAKESECRET.py "
        "--password=FAKESECRET-eq /Users/fake-home-user/x/test_outside.py "
        f"{env.root}/tests/test_inside.py 'tests/test_leak.py::test_param[FAKESECRET-node]'"
    )
    output = "\n".join([
        "E   RuntimeError: FAKESECRET-trace at /Users/fake-home-user/x",
        "\x1b[31mFAILED\x1b[0m tests/test_leak.py::test_param[FAKESECRET-param] - RuntimeError",
        "FAILED tests/test_leak.py::test_msg - ValueError: FAKESECRET-msg",
        "FAILED tests/test_leak.py::test_eq - assert 'FAKESECRET-assert' == ''",
        "FAILED tests/test_leak.py::TestX::test_p[a] - FAKESECRET - KeyError",
        "FAILED tests/test_leak.py::test_bare - assert FAKESECRET",
        "FAILED tests/test_leak.py::test_cut[a] - FAKESECRET: b]",
        "ERROR /Users/fake-home-user/x/test_outside.py - ImportError: FAKESECRET-imp",
        "\x1b[31m======= \x1b[1m5 failed\x1b[0m, 1 error in 61.00s (0:01:01) =======\x1b[0m",
    ])
    with caplog.at_level(logging.DEBUG):
        captured = _run(monkeypatch, capsys, _payload(output, command=command))
    written = env.ticket.read_text(encoding="utf-8")
    argv = " ".join(env.calls[0][0])
    for place in (written, argv, caplog.text, captured.err):
        assert "FAKESECRET" not in place
    for place in (written, argv):
        assert "fake-home-user" not in place and str(env.root) not in place
    for expected in (
        "    tests/test_inside.py\n", "    tests/test_leak.py\n", "    test_outside.py\n",
        "FAILED tests/test_leak.py::test_param - RuntimeError\n",
        "FAILED tests/test_leak.py::test_msg - ValueError\n",
        "FAILED tests/test_leak.py::test_eq\n",
        "FAILED tests/test_leak.py::TestX::test_p\n",
        "ERROR test_outside.py - ImportError\n",
        "5 failed, 1 error in 61.00s (0:01:01)",
    ):
        assert expected in written
    assert _edit_decision(env) == (None, None)


@pytest.mark.parametrize("command,output", [
    (COMMAND, "3 errors\n4 passed in 0.10s"),
    (COMMAND, "UserWarning: 1 failed attempt\n=== 4 passed, 1 warning in 0.10s ==="),
    (COMMAND + " && git log --oneline", "4 passed in 0.10s\nabc1234 fix: 3 failed"),
    (COMMAND, "tests/test_foo.py F\n1 failed"),
    ("flutter test test/a_test.dart", "00:01 +3: All tests passed!\n2 errors"),
    ("npm test", "Tests:       4 passed, 4 total\n1 failed attempt"),
], ids=["printed-errors", "warning", "git-log", "no-summary", "flutter-green", "npm-green"])
def test_failure_wording_without_summary_line_is_not_written(env, monkeypatch, capsys, command, output):
    _run(monkeypatch, capsys, _payload(output, failed=False, command=command))
    assert env.calls == []
    assert _edit_decision(env)[0] == "deny"


@pytest.mark.parametrize("command,output,line", [
    (COMMAND, "ERROR tests/test_foo.py\n!!! Interrupted !!!\n1 error in 0.13s", "1 error in 0.13s"),
    (COMMAND, "===== 1 error in 0.13s =====", "===== 1 error in 0.13s ====="),
    ("flutter test test/a_test.dart", "00:05 +3 -1: Some tests failed.", "00:05 +3 -1: Some tests failed."),
    ("dart test", "00:01 +0 ~1 -2: Some tests failed.", "00:01 +0 ~1 -2: Some tests failed."),
    ("npm test", "Tests:       1 failed, 3 passed, 4 total", "Tests:       1 failed, 3 passed, 4 total"),
    ("npm test", "      Tests  1 failed | 3 passed (4)", "Tests  1 failed | 3 passed (4)"),
    ("npm test", "  2 passing (8ms)\n  1 failing", "1 failing"),
], ids=["collect-q", "collect", "flutter", "dart", "jest", "vitest", "mocha"])
def test_summary_line_of_each_tool_is_written(env, monkeypatch, capsys, command, output, line):
    _run(monkeypatch, capsys, _payload(output, command=command))
    assert f"    {line}" in env.ticket.read_text(encoding="utf-8")
    assert _edit_decision(env) == (None, None)


def test_failed_names_are_capped(env, monkeypatch, capsys):
    names = "\n".join(f"FAILED tests/test_foo.py::test_{i} - KeyError" for i in range(25))
    _run(monkeypatch, capsys, _payload(names + "\n25 failed in 1.00s"))
    text = env.ticket.read_text(encoding="utf-8")
    assert "test_9 - KeyError" in text and "test_10 " not in text
    assert "另有 15 個未列出" in text

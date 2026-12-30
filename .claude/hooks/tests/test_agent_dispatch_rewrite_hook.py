"""agent-dispatch-rewrite-hook.py：以 PATH 前端的假 ticket 可執行檔驗證命令列、輸出與擋下行為。"""

import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lib import hook_base

HOOKS_DIR = Path(__file__).resolve().parents[1]
HOOK_PATH = HOOKS_DIR / "agent-dispatch-rewrite-hook.py"
SETTINGS_PATH = HOOKS_DIR.parent / "settings.json"
TICKET = "0.0.0-W1-001"
AGENT = "thyme-python-developer"
CLAIM = f"認領：`ticket track claim {TICKET} --as {AGENT}`"

FAKE_TICKET = """#!{python}
import json, os, sys, time
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args, ensure_ascii=False) + "\\n")
mode = os.environ.get("FAKE_MODE", "ok")
preview = "--dry-run" in args
if mode == "preview_fail" and preview:
    sys.exit(1)
if not preview:
    if mode == "rc1":
        sys.stderr.write("where.files 含目錄級寫入宣告\\n")
        sys.exit(1)
    if mode == "empty":
        sys.exit(0)
    if mode == "sleep":
        time.sleep(30)
    for index in range(15):
        sys.stderr.write("notice %d\\n" % index)
else:
    print("[DRY-RUN 未落票]")
print("Ticket: " + args[2])
print("## 任務")
if mode == "echo_summary":
    summaries = [a.split("=", 1)[1] for a in args if a.startswith("--task-summary=")]
    print(summaries[0] if summaries else "{一句話動作描述，≤ 40 字}")
"""


def _load_hook():
    spec = importlib.util.spec_from_file_location("agent_dispatch_rewrite_hook", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "CLAUDE.md").write_text("# t\n", encoding="utf-8")
    directory = tmp_path / "docs" / "work-logs" / "v0" / "v0.0" / "v0.0.0" / "tickets"
    directory.mkdir(parents=True)
    (directory / f"{TICKET}.md").write_text(
        f"---\nid: {TICKET}\nstatus: pending\n---\n", encoding="utf-8"
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "ticket"
    fake.write_text(FAKE_TICKET.replace("{python}", sys.executable), encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "calls.jsonl"))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("HOOK_TEST_ISOLATION", "1")
    hook_base.clear_project_root_cache()
    yield tmp_path
    hook_base.clear_project_root_cache()


def _calls(project: Path) -> list:
    log = project / "calls.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _prompt(extra: int = 34) -> str:
    return "\n".join(
        [f"Ticket: {TICKET}", CLAIM] + [f"約束第 {i} 條" for i in range(1, extra + 1)]
    )


def _tool_input(prompt: str, **extra) -> dict:
    return {"prompt": prompt, "subagent_type": AGENT, **extra}


def _run(module, tool_input, monkeypatch, capsys):
    payload = {"tool_name": "Agent", "tool_input": tool_input}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    capsys.readouterr()
    code = module.main()
    out, err = capsys.readouterr()
    return code, out, err


def _option(args: list, name: str):
    prefix = name + "="
    for index, arg in enumerate(args):
        if arg.startswith(prefix):
            return arg[len(prefix):]
        if arg == name:
            return args[index + 1]
    return None


@pytest.mark.parametrize("isolation", ["worktree", None])
def test_command_line_and_updated_input(project, monkeypatch, capsys, isolation):
    extra = {"name": "w1", "run_in_background": True}
    if isolation:
        extra["isolation"] = isolation
    tool_input = _tool_input(_prompt(), **extra)

    code, out, _ = _run(_load_hook(), tool_input, monkeypatch, capsys)

    assert code == 0
    preview, write = _calls(project)
    assert "--dry-run" in preview and _option(preview, "--note") is None
    assert write[:3] == ["track", "dispatch", TICKET]
    assert _option(write, "--as") == AGENT
    assert _option(write, "--commit-policy") == "agent"
    assert "--no-commit" in write
    if isolation:
        assert _option(write, "--isolation") == "worktree"
        assert _option(write, "--closing") is None
    else:
        assert _option(write, "--isolation") is None
        assert _option(write, "--closing") == "report"
    output = json.loads(out)["hookSpecificOutput"]
    assert "permissionDecision" not in output
    updated = output["updatedInput"]
    assert updated["prompt"] == f"Ticket: {TICKET}\n## 任務"
    assert {k: v for k, v in updated.items() if k != "prompt"} == {
        k: v for k, v in tool_input.items() if k != "prompt"
    }
    context = output["additionalContext"]
    assert "原文 36 行" in context and "notice 11" in context
    assert "notice 12" not in context and "另有 3 行" in context


@pytest.mark.parametrize("mode", ["rc1", "empty", "sleep"])
def test_write_failure_blocks_dispatch(project, monkeypatch, capsys, mode):
    monkeypatch.setenv("FAKE_MODE", mode)
    module = _load_hook()
    if mode == "sleep":
        monkeypatch.setattr(module, "CLI_TIMEOUT", 3)

    code, out, err = _run(module, _tool_input(_prompt()), monkeypatch, capsys)

    assert code == 2
    assert out == ""
    assert "本次派發未送出" in err
    assert "〈派發日誌〉可能已寫入" in err
    assert f'ticket track log {TICKET} --section "Problem Analysis"' in err
    assert "以同一 prompt 再次呼叫 Agent" in err
    assert f"ticket track dispatch {TICKET} --as {AGENT} --dry-run" in err


def test_unexpected_exception_after_takeover_blocks(project, monkeypatch, capsys):
    module = _load_hook()

    def _boom(*args, **kwargs):
        raise RuntimeError("故障注入")

    monkeypatch.setattr(module, "lines_to_preserve", _boom)
    code, out, err = _run(module, _tool_input(_prompt()), monkeypatch, capsys)
    assert code == 2 and out == ""
    assert "本次派發未送出" in err


def test_preview_failure_keeps_whole_prompt(project, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "preview_fail")
    prompt = _prompt()

    code, _, _ = _run(_load_hook(), _tool_input(prompt), monkeypatch, capsys)

    assert code == 0
    note = _option(_calls(project)[-1], "--note")
    assert all(line in note for line in prompt.splitlines())


def test_leading_dash_lines_are_passed_as_option_value(project, monkeypatch, capsys):
    """以「-」開頭且不含空格的行不可被 CLI 當成旗標。"""
    monkeypatch.setenv("FAKE_MODE", "preview_fail")
    prompt = "\n".join([f"Ticket: {TICKET}", "## 任務", "-改名", CLAIM])

    _run(_load_hook(), _tool_input(prompt), monkeypatch, capsys)

    write = _calls(project)[-1]
    assert "--task-summary=-改名" in write
    assert any(arg.startswith("--note=") for arg in write)


def _complete_skeleton() -> str:
    from lib.dispatch_rewrite import _load_skeleton_module

    return _load_skeleton_module().build_skeleton(
        kind="normal", ticket_id=TICKET, task_summary="{一句話動作描述，≤ 40 字}",
        agent_name=AGENT, isolation="worktree",
        test_entries=["uv --directory <checkout>/.claude/hooks run pytest"],
    )


@pytest.mark.parametrize(
    "old,new",
    [
        ("run pytest", "run pytest -x"),
        (f"claim {TICKET}", "claim 0.0.0-W1-002"),
        (f"--as {AGENT}", "--as thyme-python-developes"),
    ],
    ids=["test-entry", "ticket-id", "agent-name"],
)
def test_altered_complete_skeleton_is_sent_unchanged(
    project, monkeypatch, capsys, old, new
):
    head, rest = _complete_skeleton().split("\n", 1)
    prompt = head + "\n" + rest.replace(old, new)
    assert prompt != head + "\n" + rest

    code, out, _ = _run(_load_hook(), _tool_input(prompt), monkeypatch, capsys)

    assert (code, out) == (0, "")
    assert _calls(project) == []
    long_prompt = prompt + "\n" + "\n".join([CLAIM] * 30)
    guard = subprocess.run(
        [sys.executable, str(HOOKS_DIR / "agent-prompt-length-guard-hook.py")],
        input=json.dumps({"tool_name": "Agent", "tool_input": _tool_input(long_prompt)}),
        capture_output=True, text=True,
    )
    assert guard.returncode == 2


_NO_SUMMARY = "依票面 what 執行；〈派發日誌〉有內容時一併照最後一筆"


def _placeholder() -> str:
    from lib.dispatch_rewrite import _load_skeleton_module

    return _load_skeleton_module().DEFAULT_TASK_SUMMARY


def test_ticket_line_only_sends_fixed_summary(project, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "echo_summary")

    code, out, _ = _run(_load_hook(), _tool_input(f"Ticket: {TICKET}"), monkeypatch, capsys)

    assert code == 0
    preview, write = _calls(project)
    assert _option(preview, "--task-summary") == _NO_SUMMARY
    assert _option(write, "--task-summary") == _NO_SUMMARY
    prompt = json.loads(out)["hookSpecificOutput"]["updatedInput"]["prompt"]
    assert _NO_SUMMARY in prompt and _placeholder() not in prompt


def test_original_task_summary_is_kept(project, monkeypatch, capsys):
    prompt = "\n".join([f"Ticket: {TICKET}", "## 任務", "把函式改名", CLAIM])

    _run(_load_hook(), _tool_input(prompt), monkeypatch, capsys)

    preview, write = _calls(project)
    assert _option(preview, "--task-summary") == "把函式改名"
    assert _option(write, "--task-summary") == "把函式改名"


@pytest.mark.parametrize("mode", ["ok", "preview_fail"])
def test_placeholder_line_is_not_saved_to_log(project, monkeypatch, capsys, mode):
    monkeypatch.setenv("FAKE_MODE", mode)
    prompt = "\n".join(
        [f"Ticket: {TICKET}", "## 任務", _placeholder(), CLAIM, "不得改版號檔。"]
    )

    code, _, _ = _run(_load_hook(), _tool_input(prompt), monkeypatch, capsys)

    assert code == 0
    write = _calls(project)[-1]
    note = _option(write, "--note")
    assert _placeholder() not in note
    assert "不得改版號檔。" in note
    assert _option(write, "--task-summary") == _NO_SUMMARY


def test_out_of_scope_is_silent(project, monkeypatch, capsys):
    code, out, err = _run(_load_hook(), _tool_input("請做事"), monkeypatch, capsys)
    assert (code, out, err) == (0, "", "")
    assert _calls(project) == []


def test_script_entry_logs_takeover_and_done(project):
    proc = subprocess.run(
        [sys.executable, str(HOOK_PATH)],
        input=json.dumps({"tool_name": "Agent", "tool_input": _tool_input(_prompt())}),
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    logs = "".join(
        path.read_text(encoding="utf-8")
        for path in (project / ".claude" / "hook-logs" / "agent-dispatch-rewrite").glob("*.log")
    )
    assert f"接手 ticket={TICKET}" in logs
    assert f"改寫完成 ticket={TICKET}" in logs


def test_registered_in_settings_with_timeout_and_exec_bit():
    settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    entries = [
        hook
        for group in settings["hooks"]["PreToolUse"]
        if group.get("matcher") == "Agent"
        for hook in group["hooks"]
        if "agent-dispatch-rewrite-hook.py" in hook["command"]
    ]
    assert [entry["timeout"] for entry in entries] == [60]
    assert os.access(HOOK_PATH, os.X_OK)

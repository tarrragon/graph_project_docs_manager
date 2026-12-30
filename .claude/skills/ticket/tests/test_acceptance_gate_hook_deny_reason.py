"""擋下理由寫進 permissionDecisionReason，單獨執行與經分派器兩條路徑都讀得到。

只寫 additionalContext 時，模型看到的結果只有「Blocked by hook」。
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys

import pytest

from ticket_system.tests.test_complete_blockers import (  # noqa: F401 — repo 是 fixture
    SKILL_ROOT,
    SOURCES,
    TID,
    _env,
    _ticket,
    repo,
)

CLAUDE_DIR = SKILL_ROOT.parents[1]
GATE = SKILL_ROOT / "hooks" / "acceptance-gate-hook.py"
DISPATCHER = CLAUDE_DIR / "hooks" / "hook-dispatcher.py"
COMPLETE = f"ticket track complete {TID}"
HINT = "這個操作被擋下。"

RUN_DISPATCHER = """
import importlib.util, json, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("hook_dispatcher", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
code, out, err = module.run_group(
    "PreToolUse:Bash", sys.stdin.read(), registry_path=Path(sys.argv[2]))
sys.stdout.write(out)
sys.stderr.write(err)
sys.exit(code)
"""


def _run(root, tmp_path, command, via):
    env = _env(root)
    env.pop("PYTHONPATH", None)
    payload = json.dumps({
        "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "t1",
        "tool_input": {"command": command}, "cwd": str(root),
    })
    if via == "standalone":
        argv = [sys.executable, str(GATE)]
    else:
        registry = tmp_path / "registry.json"
        registry.write_text(json.dumps({"groups": {"PreToolUse:Bash": {
            "hooks": [{"path": ".claude/skills/ticket/hooks/acceptance-gate-hook.py"}]}}}))
        argv = [sys.executable, "-c", RUN_DISPATCHER, str(DISPATCHER), str(registry)]
    result = subprocess.run(argv, input=payload, cwd=root, env=env, capture_output=True, text=True)
    output = json.loads(result.stdout) if result.stdout.strip() else {}
    return result.returncode, output.get("hookSpecificOutput", {})


@pytest.mark.parametrize("via", ["standalone", "dispatcher"])
def test_missing_items_are_in_the_reason(repo, tmp_path, via):
    SOURCES["hook_protection"](repo)
    code, specific = _run(repo, tmp_path, COMPLETE, via)
    assert code == 2 and specific["permissionDecision"] == "deny"
    reason = specific["permissionDecisionReason"]
    assert reason.startswith(f"[acceptance-gate] {TID} 不能結案：防護類 hook ticket 缺必含項目")
    assert "產生路徑" in reason
    assert reason.count(HINT) == 1
    assert "產生路徑" not in specific.get("additionalContext", "")


@pytest.mark.parametrize("via", ["standalone", "dispatcher"])
def test_expanded_ticket_id_reason(repo, tmp_path, via):
    _ticket(repo)
    code, specific = _run(repo, tmp_path, f"ticket track complete {TID}.$i", via)
    assert code == 2
    assert "字面票號" in specific["permissionDecisionReason"]
    assert HINT in specific["permissionDecisionReason"]


def test_unresolvable_directory_reason_has_hint(repo, tmp_path):
    _ticket(repo)
    code, specific = _run(repo, tmp_path, f'cd "$X" && {COMPLETE}', "standalone")
    assert code == 2
    assert "無法靜態解析" in specific["permissionDecisionReason"]
    assert HINT in specific["permissionDecisionReason"]


def test_allowed_output_has_no_reason(repo, tmp_path):
    """對照：可結案的票不帶任何決定與理由。"""
    _ticket(repo)
    code, specific = _run(repo, tmp_path, COMPLETE, "standalone")
    assert code == 0
    assert "permissionDecision" not in specific
    assert "permissionDecisionReason" not in specific


def _load_gate_for_main(repo, monkeypatch):
    """在行程內載入閘門，讓 main() 讀到 complete 命令，供故障注入。"""
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    monkeypatch.setenv("HOOK_TEST_ISOLATION", "1")
    monkeypatch.chdir(repo)
    spec = importlib.util.spec_from_file_location("acceptance_gate_hook_deny_reason", GATE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": COMPLETE}, "cwd": str(repo)}
    monkeypatch.setattr(module, "read_json_from_stdin", lambda _logger: payload)
    return module


def _boom(*_args, **_kwargs):
    raise RuntimeError("組裝故障注入")


def test_output_assembly_failure_keeps_block(repo, tmp_path, monkeypatch, capsys):
    """清單組裝拋例外時仍以結束碼 2 擋下並帶理由；放行的票組裝失敗照舊走外層處理。"""
    module = _load_gate_for_main(repo, monkeypatch)
    monkeypatch.setattr(module, "generate_hook_output", _boom)

    SOURCES["hook_protection"](repo)
    assert module.main() == module.EXIT_BLOCK
    captured = capsys.readouterr()
    assert "缺必含項目" in json.loads(captured.out)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "組裝故障注入" in captured.err

    _ticket(repo)
    assert module.main() == module.EXIT_ERROR


def test_reason_text_failure_keeps_block(repo, monkeypatch, capsys):
    """理由文字本身組裝拋例外時仍以結束碼 2 擋下，理由改用固定文字。"""
    module = _load_gate_for_main(repo, monkeypatch)
    monkeypatch.setattr(module, "_block_reason_text", _boom)

    SOURCES["hook_protection"](repo)
    assert module.main() == module.EXIT_BLOCK
    specific = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert specific["permissionDecision"] == "deny"
    assert module.BLOCK_REASON_FALLBACK in specific["permissionDecisionReason"]

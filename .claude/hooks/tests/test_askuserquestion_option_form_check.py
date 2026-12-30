#!/usr/bin/env python3
"""AskUserQuestion Option Form Check Hook 測試。

形式缺漏（只提示）：三類各一個輸入斷言提示含欄位路徑；對照為完整 payload 不觸發。
類別與依據標示（擋下）：缺少或不合格時 deny 並指出第幾題；對照為合格標示放行。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK_PATH = Path(__file__).parent.parent / "askuserquestion-option-form-check-hook.py"


def _run(payload, raw=None):
    env = dict(os.environ, HOOK_TEST_ISOLATION="1")
    proc = subprocess.run(
        [sys.executable, str(HOOK_PATH)],
        input=raw if raw is not None else json.dumps(payload),
        capture_output=True, text=True, timeout=20, env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr


LABEL = "\n類別：授權｜依據：測試票〈評估〉"


def _auq(question, options, tool_input_as_str=False, label=LABEL):
    ti = {"questions": [{"question": question + label, "header": "h", "options": options}]}
    return {
        "tool_name": "AskUserQuestion",
        "tool_input": json.dumps(ti) if tool_input_as_str else ti,
    }


GOOD_OPTS = [
    {"label": "方案甲", "description": "採用甲，結果是延遲降低，代價是需要改寫兩個模組"},
    {"label": "方案乙", "description": "維持現狀，結果是無風險，代價是問題延續"},
]
GOOD_Q = "hook 檢查要採用方案甲還是方案乙？"


def test_good_payload_no_hint():
    code, out, _ = _run(_auq(GOOD_Q, GOOD_OPTS))
    assert code == 0
    assert "askuserquestion-rules" not in out
    assert "additionalContext" not in out


def test_blank_description_hits_with_path():
    opts = [{"label": "甲", "description": "   "}, GOOD_OPTS[1]]
    code, out, _ = _run(_auq(GOOD_Q, opts))
    assert code == 0
    assert "questions[0].options[0].description" in out
    assert "askuserquestion-rules" in out


def test_description_equals_label_hits():
    opts = [GOOD_OPTS[0], {"label": "方案乙", "description": " 方案乙 "}]
    code, out, _ = _run(_auq(GOOD_Q, opts))
    assert code == 0
    assert "questions[0].options[1].description" in out
    assert "與 label 相同" in out


def test_demonstrative_question_hits():
    code, out, _ = _run(_auq("上述方案要採用哪一個？", GOOD_OPTS))
    assert code == 0
    assert "questions[0].question" in out
    assert "上述" in out


def test_good_differs_from_defective():
    _, good, _ = _run(_auq(GOOD_Q, GOOD_OPTS))
    _, bad, _ = _run(_auq("上述方案要採用哪一個？", GOOD_OPTS))
    assert good != bad and "questions[0].question" in bad


def test_common_words_not_flagged():
    code, out, _ = _run(_auq("這個問題以上都不是，要選哪個？", GOOD_OPTS))
    assert code == 0 and "additionalContext" not in out


def test_tool_input_string_form():
    code, out, _ = _run(_auq("上述方案？", GOOD_OPTS, tool_input_as_str=True))
    assert code == 0 and "questions[0].question" in out


def test_non_auq_passes():
    code, out, _ = _run({"tool_name": "Bash", "tool_input": {"command": "ls"}})
    assert code == 0 and "additionalContext" not in out


def test_bad_json_fail_open():
    code, out, _ = _run(None, raw="{not json")
    assert code == 0 and "additionalContext" not in out


def test_unexpected_structure_fail_open():
    code, out, _ = _run({"tool_name": "AskUserQuestion",
                         "tool_input": {"questions": [{"options": "oops"}, 5]}})
    assert code == 0


# ---- 類別與依據標示 ----


def _multi(*questions):
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": "AskUserQuestion",
        "tool_input": {"questions": [
            {"question": q, "header": "h", "options": GOOD_OPTS} for q in questions
        ]},
    }


def _deny_reason(payload):
    """deny 時回傳理由，放行時回傳 None。"""
    code, out, _ = _run(payload)
    assert code == 0
    specific = json.loads(out)["hookSpecificOutput"] if out.strip() else {}
    if specific.get("permissionDecision") != "deny":
        return None
    return specific["permissionDecisionReason"]


def test_only_unmarked_question_is_named():
    marked = GOOD_Q + LABEL
    reason = _deny_reason(_multi(marked, marked, GOOD_Q, marked))
    assert "第 3 題：沒有「類別：」標示" in reason
    assert not any(f"第 {n} 題" in reason for n in (1, 2, 4))
    assert "題目還沒送給用戶" in reason
    assert "先做 WRAP" in reason and "自行決定並記錄" in reason and "無量測依據" in reason


@pytest.mark.parametrize("label", [
    "\n類別：授權｜依據：3.0.0-W1-001〈評估〉",
    "\n類別：品味｜依據：3.0.0-W1-001",
    "\n類別：用戶事實",
    "\n類別：用戶事實｜依據：",
    "\n類別: 授權 | 依據: roadmap 第 5 節",
    "（類別：授權｜依據：3.0.0-W1-001）",
    "（類別：用戶事實）",
    "（類別：授權｜依據：協調票（第 3 段））",
])
def test_valid_labels_allowed(label):
    assert _deny_reason(_multi(GOOD_Q + label)) is None


@pytest.mark.parametrize("label,problem", [
    ("", "沒有「類別：」標示"),
    ("\n類別：未擴增｜依據：直覺", "類別「未擴增」不是"),
    ("\n類別：｜依據：3.0.0-W1-001", "類別「」不是"),
    ("\n選項來源：未擴增", "沒有「類別：」標示"),
    ("\n類別：授權", "類別為授權，沒有寫依據"),
    ("\n類別：品味｜依據：  ", "類別為品味，沒有寫依據"),
    ("\n類別：授權｜依據：<票號或段名>", "類別為授權，沒有寫依據"),
    ("\n類別：{授權、品味、用戶事實擇一}｜依據：{票號或段名}", "類別「{授權、品味、用戶事實擇一}」不是"),
    ("（類別：授權｜依據：）", "類別為授權，沒有寫依據"),
    ("（類別：授權｜依據：<票號或段名>）", "類別為授權，沒有寫依據"),
])
def test_invalid_labels_denied(label, problem):
    assert f"第 1 題：{problem}" in _deny_reason(_multi(GOOD_Q + label))


def test_label_only_in_description_is_denied():
    """對照：同一標示寫在 question 時放行。"""
    payload = _multi(GOOD_Q)
    payload["tool_input"]["questions"][0]["options"] = [
        {"label": "甲", "description": "做甲，延遲降低。類別：授權｜依據：測試票"}, GOOD_OPTS[1]]
    assert "第 1 題：沒有「類別：」標示" in _deny_reason(payload)
    payload["tool_input"]["questions"][0]["question"] = GOOD_Q + LABEL
    assert _deny_reason(payload) is None


def test_repeated_unmarked_is_still_denied():
    payload = dict(_multi(GOOD_Q), session_id="same-session")
    assert _deny_reason(payload) and _deny_reason(payload)


def test_label_and_form_issues_share_one_message():
    payload = _multi("上述方案要採用哪一個？")
    reason = _deny_reason(payload)
    assert "沒有「類別：」標示" in reason
    assert "questions[0].question：以指示詞「上述」" in reason


@pytest.mark.parametrize("questions", [
    [5],
    [{"question": GOOD_Q, "options": "oops"}],
    [{"options": GOOD_OPTS}],
    [{"question": GOOD_Q, "options": GOOD_OPTS}, {"question": None, "options": GOOD_OPTS}],
])
def test_unexpected_input_allows_with_warning(questions):
    code, out, err = _run({"tool_name": "AskUserQuestion", "tool_input": {"questions": questions}})
    assert code == 0
    assert "permissionDecision" not in out
    assert "標示檢查無法執行，放行" in err


def _load():
    import importlib.util
    spec = importlib.util.spec_from_file_location("auq_option_form", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_check_exception_allows_with_warning(monkeypatch, capsys):
    module = _load()

    def boom(_questions):
        raise RuntimeError("故障注入")

    monkeypatch.setattr(module, "find_label_issues", boom)
    logger = __import__("logging").getLogger("auq-test")
    assert module.check_labels([], logger) == []
    assert "故障注入" in capsys.readouterr().err


def test_reason_assembly_failure_keeps_deny(monkeypatch, capsys):
    module = _load()

    def boom(*_args):
        raise RuntimeError("故障注入")

    monkeypatch.setattr(module, "build_deny_reason", boom)
    monkeypatch.setattr(module, "read_json_from_stdin", lambda _logger: _multi(GOOD_Q))
    monkeypatch.setenv("HOOK_TEST_ISOLATION", "1")
    assert module.main() == 0
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["permissionDecision"] == "deny"


CLAUDE_DIR = HOOK_PATH.parent.parent


@pytest.mark.parametrize("path", [
    "references/ticket-askuserquestion-templates.md",
    "references/askuserquestion-scene-details.md",
])
def test_every_question_example_has_label(path):
    lines = [
        line for line in (CLAUDE_DIR / path).read_text(encoding="utf-8").splitlines()
        if line.lstrip().startswith(('"question": "', 'question: "'))
    ]
    assert lines
    assert [line for line in lines if "\\n類別：" not in line] == []


def test_sync_pull_question_example_passes_the_check():
    text = (CLAUDE_DIR / "commands/sync-pull.md").read_text(encoding="utf-8")
    question = text.split('question: "', 1)[1].split('"', 1)[0]
    assert _deny_reason(_multi(question)) is None

"""提醒文字分類：由執行者判定的提醒 vs 仍要求發問的提醒。

只有流程省略（場景 #12）與批量變更前備份（場景 #15）要求發問，其餘提醒寫明
由執行者判定並在回覆寫明。新增 `_REMINDER` 常數而未歸類時本檔轉紅。
"""

import pytest

from lib.ask_user_question_reminders import (
    AskUserQuestionReminders,
    AUQOptionPatternMessages,
)

FORBIDDEN = ("必須使用 AskUserQuestion", "強制提醒")

# 常數名 -> (場景標記, 該場景特有字串)
JUDGED_BY_EXECUTOR = {
    "DISPATCH_REMINDER": ("場景 #7", "直接並行派發"),
    "DECISION_REMINDER": ("[決策場景]", "〈前置關卡〉"),
    "COMMIT_HANDOFF_REMINDER": ("場景 #16、#11", "錯誤模式"),
    "COMMIT_HANDOFF_SKIP16_REMINDER": ("場景 #11", "work-selection-priority"),
    "WAVE_COMPLETION_REMINDER": ("場景 #3", "/parallel-evaluation"),
    "POST_TASK_ROUTE_REMINDER": ("場景 #13", "發布本身交用戶"),
    "POST_PHASE3B_ROUTE_REMINDER": ("場景 #13", "Phase 3b"),
    "POST_PHASE4_ROUTE_REMINDER": ("場景 #13", "/tech-debt-capture"),
    "PARALLEL_EVAL_TRIGGER_REMINDER": ("場景 #14", "觸發條件"),
    "ERROR_PATTERN_REMINDER": ("場景 #17", "不建票"),
    "HANDOFF_DIRECTION_REMINDER": ("場景 #9", "/ticket track claim"),
    "HANDOFF_ALL_BLOCKED_REMINDER": ("場景 #9", "本次不建議票號"),
    "POST_TICKET_COMPLETE_CHECKPOINT_REMINDER": ("[結案後]", "佇列"),
}

STILL_ASKS = ("PROCESS_SKIP_REMINDER", "BULK_CHANGE_BACKUP_REMINDER")

FORMAT_ARGS = {
    "scenario": "A",
    "scenario_name": "程式碼審查",
    "task_type": "IMP",
    "file_list": "  - PC-001.md",
    "sibling_count": 2,
    "sibling_list": "  - X-1",
    "next_ticket_id": "X-1",
}


@pytest.mark.parametrize("name", sorted(JUDGED_BY_EXECUTOR))
def test_executor_judged_reminders(name):
    marker, specific = JUDGED_BY_EXECUTOR[name]
    text = getattr(AskUserQuestionReminders, name).format(**FORMAT_ARGS)

    assert marker in text
    assert specific in text
    assert "回覆寫明" in text
    for phrase in FORBIDDEN:
        assert phrase not in text


@pytest.mark.parametrize("name", STILL_ASKS)
def test_asking_reminders_keep_ask_wording(name):
    text = getattr(AskUserQuestionReminders, name)

    for phrase in FORBIDDEN:
        assert phrase in text


def test_every_reminder_constant_is_classified():
    constants = {n for n in vars(AskUserQuestionReminders) if n.endswith("_REMINDER")}

    assert constants == set(JUDGED_BY_EXECUTOR) | set(STILL_ASKS)


def test_option_pattern_reminder_passes_front_gate_first():
    text = AUQOptionPatternMessages.REMINDER

    assert "〈前置關卡〉" in text
    assert "改用 AskUserQuestion 工具" in text


@pytest.mark.parametrize("text", [
    AskUserQuestionReminders.DECISION_REMINDER,
    AUQOptionPatternMessages.REMINDER,
], ids=["decision", "option-pattern"])
def test_no_blocking_dialog_while_work_is_waiting(text):
    assert "不依賴答案的工作" in text
    assert "提問視窗" in text

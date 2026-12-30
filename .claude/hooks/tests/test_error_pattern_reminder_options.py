"""場景 #17 錯誤經驗改進提醒的文字。

機械式改寫票（只改出處、版本、欄位）歸屬正確仍會觸發場景 #17；提醒須寫明
這類改寫不建票，且不預設推薦任何處置。
"""

from lib.hook_messages import AskUserQuestionMessages

FILE_LINE = "  - .claude/error-patterns/process-compliance/PC-001-x.md"
REMINDER = AskUserQuestionMessages.ERROR_PATTERN_REMINDER.format(file_list=FILE_LINE)


def test_lists_files():
    assert FILE_LINE in REMINDER


def test_mechanical_rewrite_does_not_create_ticket():
    assert "機械式改寫（只改出處、版本、欄位）不建票" in REMINDER


def test_pending_lesson_without_ticket_creates_one():
    assert "有待落地的教訓且沒有對應票就建票" in REMINDER


def test_no_recommended_marker_anywhere():
    assert "Recommended" not in REMINDER

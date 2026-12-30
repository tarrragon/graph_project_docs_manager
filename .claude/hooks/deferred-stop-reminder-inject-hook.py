#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""
UserPromptSubmit hook：把 Stop 記下的訊號併成一則提示注入。

Why：Stop 的 additionalContext 會使模型多跑一回合；Stop 端只記訊號
（evaluate-session、session-experience-persistence-reminder、
ticket-md-auto-commit），在下一則 prompt 併送。達標條件與狀態檔見 .claude/lib/deferred_stop_reminder.py。

異常一律放行（exit 0、不輸出）並寫日誌。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import (
    emit_model_reminder,
    read_json_from_stdin,
    run_hook_safely,
    setup_hook_logging,
)
from lib.deferred_stop_reminder import Due, mark_sent, take_due

HOOK_NAME = "deferred-stop-reminder-inject"
NO_REPLY = "沒有就不必回覆"
MAX_LISTED_TICKETS = 5
MAX_LISTED_NOTICES = 3


def format_ticket_list(tickets: list) -> str:
    """最多列 MAX_LISTED_TICKETS 個，超過時附總數。"""
    listed = ", ".join(tickets[:MAX_LISTED_TICKETS])
    if len(tickets) > MAX_LISTED_TICKETS:
        return "{} 等 {} 張".format(listed, len(tickets))
    return listed


def format_notices(notices: dict) -> list:
    """依鍵排序，最多列 MAX_LISTED_NOTICES 則，超過時附其餘則數。"""
    lines = ["[票務提交] {}".format(notices[k]) for k in sorted(notices)[:MAX_LISTED_NOTICES]]
    rest = len(notices) - MAX_LISTED_NOTICES
    if rest > 0:
        lines.append(
            "[票務提交] 另有 {} 則，見 .claude/hook-logs/ticket-md-auto-commit/".format(rest)
        )
    return lines


def format_reminder(due: Due) -> str:
    """評估與票號三行以內，票務提交另計；評估與票號的首行註明沒有就不必回覆。"""
    lines = []
    if due.eval_due:
        lines.append(
            "[ContinuousLearning] {}：上次提示後有寫入類動作，"
            "有可萃取的經驗（error-pattern／規則／docs）嗎？".format(NO_REPLY)
        )
        lines.append(
            "是否被用戶糾正流程或判斷？是則依 .claude/pm-rules/pm-quality-baseline.md "
            "規則 7〈糾正條款〉判定是否回報框架（「已有規則涵蓋」不是不回報的理由）"
        )
    if due.tickets:
        prefix = "[Session Context] " + ("" if lines else NO_REPLY + "：")
        lines.append(
            "{}未持久化的票：{}（需要本 session 脈絡者，建議 /clear 前寫入票面）".format(
                prefix, format_ticket_list(due.tickets)
            )
        )
    lines.extend(format_notices(due.notices))
    return "\n".join(lines)


def main() -> int:
    logger = setup_hook_logging(HOOK_NAME)
    payload = read_json_from_stdin(logger)
    if not isinstance(payload, dict):
        logger.info("無 payload，不輸出")
        return 0
    due = take_due(payload, logger)
    if due is None:
        logger.info("未達標，不輸出")
        return 0
    # 先標記再輸出：標記寫不進去時不輸出，避免每則 prompt 重送
    if not mark_sent(payload, logger, due):
        return 0
    emit_model_reminder("UserPromptSubmit", format_reminder(due), input_data=payload)
    logger.info(
        "已注入提示: 評估={} 票號={} 票務提交={}".format(
            due.eval_due, len(due.tickets), len(due.notices)
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(run_hook_safely(main, HOOK_NAME))

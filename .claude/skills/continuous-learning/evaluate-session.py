#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""
Continuous Learning - Session Evaluator (Stop hook)

只記訊號，不輸出：Stop 的 additionalContext 會使模型多跑一回合。
每次讀上次位移之後新增的逐字稿內容，統計使用者訊息數與寫入類動作
（Edit、Write、NotebookEdit，以及 Bash 的 git commit 與 ticket 寫入命令），
寫入狀態檔。提示由下一次 UserPromptSubmit 併送
（.claude/hooks/deferred-stop-reminder-inject-hook.py）。
"""

import json
import sys
import time
from pathlib import Path

# .claude/ 加入搜尋路徑以使用 lib
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from lib import read_json_from_stdin, run_hook_safely, setup_hook_logging
from lib.deferred_stop_reminder import record_signal
from lib.git_command_parse import (
    find_git_invocations,
    parse_command_statements,
    skip_prefix_wrapper_count,
)
from lib.ticket_command_parse import find_ticket_track_invocations

HOOK_NAME = "evaluate-session"
DEFAULT_MIN_SESSION_LENGTH = 10
WRITE_TOOLS = ("Edit", "Write", "NotebookEdit")
TICKET_WRITE_VERBS = (
    "claim", "complete", "finish", "close", "release", "batch-claim", "batch-complete",
    "append-log", "commit", "phase", "check-acceptance", "set-acceptance", "add-acceptance",
    "add-spawn-request", "resolve-spawn-request", "set-who", "set-title", "set-what",
    "set-when", "set-where", "set-why", "set-how", "set-priority",
)


def _min_session_length(logger) -> int:
    config_file = Path(__file__).parent / "config.json"
    try:
        config = json.loads(config_file.read_text(encoding="utf-8"))
        return int(config.get("min_session_length", DEFAULT_MIN_SESSION_LENGTH))
    except FileNotFoundError:
        return DEFAULT_MIN_SESSION_LENGTH
    except (OSError, ValueError, TypeError, AttributeError) as e:
        logger.info("config.json 讀取失敗，用預設值: {}".format(e))
        return DEFAULT_MIN_SESSION_LENGTH


def _is_write_command(command: str) -> bool:
    """以 token 判定 Bash 命令是否為 git commit 或 ticket 寫入；無法解析視為否。"""
    if find_git_invocations(command, {"commit"}):
        return True
    if find_ticket_track_invocations(command, TICKET_WRITE_VERBS):
        return True
    for statement in parse_command_statements(command) or []:
        i = skip_prefix_wrapper_count(statement)
        if statement[i:i + 2] == ["ticket", "create"]:
            return True
    return False


def _is_write_action(block: dict) -> bool:
    if block.get("type") != "tool_use":
        return False
    if block.get("name") in WRITE_TOOLS:
        return True
    if block.get("name") != "Bash":
        return False
    command = (block.get("input") or {}).get("command")
    return isinstance(command, str) and _is_write_command(command)


def _count_entry(entry: dict) -> tuple:
    """回傳 (使用者訊息數, 寫入類動作數)。"""
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    if entry.get("type") == "assistant":
        return 0, sum(1 for b in blocks if _is_write_action(b))
    if entry.get("type") != "user" or entry.get("isMeta"):
        return 0, 0
    only_tool_results = blocks and all(b.get("type") == "tool_result" for b in blocks)
    return (0 if only_tool_results else 1), 0


def _read_new_lines(transcript: Path, offset: int) -> tuple:
    """回傳 (位移之後的完整行, 新位移, 是否從頭重讀)。檔案變短視為改寫，從頭讀。"""
    with transcript.open("rb") as f:
        size = f.seek(0, 2)
        restarted = offset > size
        offset = 0 if restarted else offset
        f.seek(offset)
        chunk = f.read()
    complete = chunk[: chunk.rfind(b"\n") + 1]
    return complete, offset + len(complete), restarted


def scan_transcript(transcript: Path, previous: dict, min_length: int, logger):
    """把新增內容併入舊狀態；session 太短回傳 None（不寫、下次從同位移再讀）。"""
    chunk, offset, restarted = _read_new_lines(transcript, int(previous.get("offset", 0)))
    total = chunk.count(b'"type":"user"')
    total += 0 if restarted else int(previous.get("total_user_entries", 0))
    if total < min_length:
        logger.info("Session 太短（{} 則），不記錄".format(total))
        return None
    users = writes = 0
    for line in chunk.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            new_users, new_writes = _count_entry(entry)
            users += new_users
            writes += new_writes
    logger.info("新增使用者訊息 {}、寫入類動作 {}".format(users, writes))
    return {
        "offset": offset,
        "total_user_entries": total,
        "user_messages": int(previous.get("user_messages", 0)) + users,
        "write_actions": int(previous.get("write_actions", 0)) + writes,
        "last_write_at": time.time() if writes else previous.get("last_write_at"),
    }


def main() -> int:
    logger = setup_hook_logging(HOOK_NAME)
    payload = read_json_from_stdin(logger) or {}
    if payload.get("stop_hook_active"):
        logger.info("stop_hook_active 為真，不記錄")
        return 0

    transcript = Path(str(payload.get("transcript_path") or ""))
    if not transcript.is_file():
        logger.info("transcript_path 缺少或讀不到，不記錄")
        return 0

    min_length = _min_session_length(logger)
    if record_signal(
        payload, logger,
        scan=lambda previous: scan_transcript(transcript, previous, min_length, logger),
    ):
        logger.info("已記錄評估訊號")
    return 0


if __name__ == "__main__":
    sys.exit(run_hook_safely(main, HOOK_NAME))

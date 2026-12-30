#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["pyyaml"]
# ///
"""PreToolUse:Agent 派發改寫：個別內容存入票面，prompt 換成 CLI 骨架。

接手條件見 lib/dispatch_rewrite.takeover。接手後任何失敗都以結束碼 2 擋下
（派發不送出）；不接手的派發不輸出任何內容。
"""

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib import get_project_root, read_json_from_stdin, run_hook_safely, setup_hook_logging  # noqa: E402
from lib.dispatch_rewrite import lines_to_preserve, takeover  # noqa: E402
from lib.hook_io import BLOCK_REASON_FALLBACK, build_text_or_fallback  # noqa: E402

HOOK_NAME = "agent-dispatch-rewrite"
# 預覽與正式寫入各一次，合計須低於 settings.json 註冊的 60 秒
CLI_TIMEOUT = 25
NOTE_JOINER = "；"
NOTICE_LIMIT = 12
DETAIL_LIMIT = 300
NO_SUMMARY_TEXT = "依票面 what 執行；〈派發日誌〉有內容時一併照最後一筆"


def build_command(parsed, tool_input, preserved=()):
    """組 `ticket track dispatch` 命令列。

    自由文字以 `--旗標=值` 傳遞：以「-」開頭的行才不會被 CLI 當成旗標。
    """
    cmd = ["ticket", "track", "dispatch", parsed.ticket_id,
           "--as", tool_input["subagent_type"],
           "--commit-policy", parsed.commit_policy, "--no-commit"]
    if tool_input.get("isolation") == "worktree":
        cmd += ["--isolation", "worktree"]
    else:
        cmd += ["--closing", "complete" if parsed.closing_complete else "report"]
    # 不帶時 CLI 代入未填寫的佔位字；預覽與正式寫入共用本函式，兩次輸出一致
    cmd.append("--task-summary=" + (parsed.task_summary or NO_SUMMARY_TEXT))
    if preserved:
        cmd.append("--note=" + NOTE_JOINER.join(preserved))
    return cmd


def _run_cli(cmd):
    return subprocess.run(
        cmd, capture_output=True, encoding="utf-8", errors="replace",
        timeout=CLI_TIMEOUT, cwd=get_project_root(),
    )


def _regenerate(logger, parsed, tool_input):
    """以同一組參數預覽骨架；失敗回傳 None（呼叫端保留整份原文）。"""
    try:
        proc = _run_cli(build_command(parsed, tool_input) + ["--dry-run"])
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("預覽骨架失敗，保留整份原文 ticket=%s：%s", parsed.ticket_id, exc)
        return None
    if proc.returncode != 0 or f"Ticket: {parsed.ticket_id}" not in proc.stdout.splitlines():
        logger.warning(
            "預覽骨架失敗，保留整份原文 ticket=%s：結束碼 %d", parsed.ticket_id, proc.returncode
        )
        return None
    return proc.stdout


def _fail_message(parsed, tool_input, detail):
    agent = tool_input.get("subagent_type")
    return (
        f"[派發改寫] 失敗，本次派發未送出：{detail}\n"
        "〈派發日誌〉可能已寫入這次的內容，重派前先看最後一筆："
        f"ticket track log {parsed.ticket_id} --section \"Problem Analysis\"\n"
        "重派：以同一 prompt 再次呼叫 Agent；要先查原因時執行 "
        f"ticket track dispatch {parsed.ticket_id} --as {agent} --dry-run"
    )


def _fail(logger, parsed, tool_input, detail):
    logger.error("改寫失敗 ticket=%s：%s", parsed.ticket_id, detail)
    text = build_text_or_fallback(
        lambda: _fail_message(parsed, tool_input, detail),
        "[派發改寫] 失敗，本次派發未送出。" + BLOCK_REASON_FALLBACK, HOOK_NAME, logger,
    )
    sys.stderr.write(text + "\n")
    return 2


def _notice_context(parsed, preserved, stderr):
    context = (
        f"[派發改寫] 原文 {parsed.line_count} 行已換成 CLI 骨架；{len(preserved)} 行與骨架不同的內容存入 "
        f"{parsed.ticket_id}〈派發日誌〉。代理人只收到骨架，要補充約束請寫票面或以 SendMessage 告知。"
    )
    notices = [ln for ln in stderr.splitlines() if ln.strip()]
    if not notices:
        return context
    context += "\nCLI 提示：\n" + "\n".join(notices[:NOTICE_LIMIT])
    if len(notices) > NOTICE_LIMIT:
        context += (
            f"\n（另有 {len(notices) - NOTICE_LIMIT} 行，"
            f"見 ticket track dispatch-readiness {parsed.ticket_id}）"
        )
    return context


def _rewrite(logger, parsed, tool_input):
    """寫入票面並輸出 updatedInput；回傳結束碼。"""
    regenerated = _regenerate(logger, parsed, tool_input)
    preserved = lines_to_preserve(tool_input.get("prompt"), regenerated)
    logger.info(
        "接手 ticket=%s 原文 %d 行、保留 %d 行",
        parsed.ticket_id, parsed.line_count, len(preserved),
    )
    proc = _run_cli(build_command(parsed, tool_input, preserved))
    skeleton = proc.stdout.strip()
    if proc.returncode != 0 or skeleton.split("\n", 1)[0] != f"Ticket: {parsed.ticket_id}":
        output = (proc.stderr or proc.stdout).strip()[-DETAIL_LIMIT:]
        return _fail(logger, parsed, tool_input, f"結束碼 {proc.returncode}：{output}")
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "updatedInput": {**tool_input, "prompt": skeleton},
        "additionalContext": _notice_context(parsed, preserved, proc.stderr),
    }}, ensure_ascii=False))
    logger.info("改寫完成 ticket=%s 骨架 %d 行", parsed.ticket_id, len(skeleton.splitlines()))
    return 0


def main():
    logger = setup_hook_logging(HOOK_NAME)
    data = read_json_from_stdin(logger)
    if not data or data.get("tool_name") != "Agent":
        return 0
    tool_input = data.get("tool_input") or {}
    if isinstance(tool_input, str):
        tool_input = json.loads(tool_input)
    parsed = takeover(tool_input)
    if parsed is None:
        logger.info("不接手")
        return 0
    try:
        return _rewrite(logger, parsed, tool_input)
    except Exception as exc:  # noqa: BLE001 — 接手後的任何失敗都要擋下並說明
        logger.debug("改寫例外", exc_info=True)
        return _fail(logger, parsed, tool_input, f"{type(exc).__name__}: {exc}")


if __name__ == "__main__":
    sys.exit(run_hook_safely(main, HOOK_NAME, fail_closed=True))

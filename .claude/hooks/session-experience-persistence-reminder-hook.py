#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.10"
# dependencies = ["pyyaml"]
# ///

"""
Session 經驗持久化記錄 Hook (v2.0.0)

Stop hook — 記下需要當前 session context 的票號，不輸出。

目的:
    對沖 /clear 建議。當 session 中建立了審查/分析/review 類型的 Ticket，
    這些 Ticket 的執行可能需要當前 session 的 context 作為輸入。
    Stop 的 additionalContext 會使模型多跑一回合，故本 hook 只記票號，
    由下一次 UserPromptSubmit 併送
    （.claude/hooks/deferred-stop-reminder-inject-hook.py）。

運作方式:
    1. 掃描今天建立的 pending 狀態 Ticket
    2. 識別「context 敏感」的 Ticket（審查、分析、review 類型）
    3. 本 session 尚未記過的票號寫入狀態檔
"""

import sys
import json
import re
from pathlib import Path
from datetime import datetime

# 加入 hook_utils 路徑
sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))

from lib.deferred_stop_reminder import record_signal
from lib.hook_base import get_shared_state_root
from lib import (
    setup_hook_logging,
    run_hook_safely,
    get_project_root,
    read_json_from_stdin,
    find_ticket_files,
    parse_ticket_frontmatter,
)

# --- 常數 ---

# 判定為「context 敏感」的關鍵詞（出現在 title 或 what 欄位）
# 只含「需要當前 session context 作為輸入」的審查/分析類型
# 排除「驗證」（通常是獨立的測試操作，不依賴 session context）
CONTEXT_SENSITIVE_KEYWORDS = [
    "審查", "review", "audit",
    "分析", "analysis",
    "多視角", "code review",
    "檢討", "評估報告",
]

# 判定為「context 敏感」的 Ticket 類型
CONTEXT_SENSITIVE_TYPES = {"ANA", "analysis"}

# 只檢查這些狀態的 Ticket（尚未執行的）
PENDING_STATUSES = {"pending", "in_progress"}


def is_created_today(frontmatter: dict) -> bool:
    """
    檢查 Ticket 是否今天建立。

    Args:
        frontmatter: Ticket frontmatter 字典

    Returns:
        bool - 是否今天建立
    """
    created_str = frontmatter.get("created", "")
    if not created_str:
        return False

    try:
        today = datetime.now().strftime("%Y-%m-%d")
        # created 欄位可能是 '2026-04-01' 或 '2026-04-01T12:00:00'
        return str(created_str).startswith(today)
    except Exception:
        return False


def is_context_sensitive(frontmatter: dict) -> bool:
    """
    判斷 Ticket 是否為「context 敏感」類型 — 執行時可能需要建立它的 session context。

    判斷依據:
    1. Ticket 類型是 ANA/analysis
    2. title 或 what 欄位包含審查/review/分析等關鍵詞

    Args:
        frontmatter: Ticket frontmatter 字典

    Returns:
        bool - 是否為 context 敏感
    """
    ticket_type = str(frontmatter.get("type", "")).upper()
    if ticket_type in CONTEXT_SENSITIVE_TYPES:
        return True

    # 檢查 title 和 what 欄位
    title = str(frontmatter.get("title", "")).lower()
    what = str(frontmatter.get("what", "")).lower()
    text_to_check = f"{title} {what}"

    for keyword in CONTEXT_SENSITIVE_KEYWORDS:
        if keyword.lower() in text_to_check:
            return True

    return False


def scan_context_sensitive_tickets(project_root: Path, logger) -> list:
    """
    掃描今天建立、尚未執行、且為 context 敏感類型的 Ticket。

    跨版本掃描所有 ticket 目錄，不依賴 todolist 的 active 版本。

    Args:
        project_root: 專案根目錄
        logger: 日誌記錄器

    Returns:
        list[dict] - context 敏感 Ticket 清單，各含 id、title、type
    """
    sensitive_tickets = []

    ticket_files = find_ticket_files(project_root, logger=logger)
    if not ticket_files:
        logger.debug("無 Ticket 檔案")
        return sensitive_tickets

    for ticket_path in ticket_files:
        try:
            frontmatter = parse_ticket_frontmatter(ticket_path, logger)
            if not frontmatter:
                continue

            status = str(frontmatter.get("status", "")).lower()
            if status not in PENDING_STATUSES:
                continue

            if not is_created_today(frontmatter):
                continue

            if not is_context_sensitive(frontmatter):
                continue

            ticket_id = frontmatter.get("id", ticket_path.stem)
            title = frontmatter.get("title", "無標題")
            ticket_type = frontmatter.get("type", "unknown")

            sensitive_tickets.append({
                "id": ticket_id,
                "title": title,
                "type": ticket_type,
            })
            logger.info(f"偵測到 context 敏感 Ticket: {ticket_id} ({title})")

        except Exception as e:
            logger.warning(f"解析 Ticket 失敗 ({ticket_path.name}): {e}")

    return sensitive_tickets


def scan_tickets(logger) -> list:
    """掃描 context 敏感票；掃描失敗回傳空清單（已記錄日誌）。"""
    try:
        project_root = get_shared_state_root(get_project_root())
        logger.debug(f"專案根目錄: {project_root}")
        return scan_context_sensitive_tickets(project_root, logger)
    except Exception as e:
        logger.critical(f"Hook 執行錯誤: {e}", exc_info=True)
        return []


# --- 節流狀態（以 session_id 分檔，記錄該 session 已提醒過的票 ID）---

STATE_FILE_PREFIX = "persistence-reminder-"
STATE_MAX_AGE_SECONDS = 7 * 24 * 3600


def get_state_dir() -> Path:
    """狀態檔目錄（測試以 monkeypatch 覆寫）。"""
    return get_shared_state_root(get_project_root()) / ".claude" / "hook-state"


def state_file_for(session_id: str) -> Path:
    """session_id 消毒後組成檔名，避免路徑穿越。"""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", session_id)[:128]
    return get_state_dir() / f"{STATE_FILE_PREFIX}{safe}.json"


def load_notified_ids(state_file: Path, logger) -> set:
    """讀取已提醒票 ID；檔案不存在或讀取失敗皆回傳空集合（fail-open，失敗記日誌）。"""
    if not state_file.exists():
        return set()
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return set(str(x) for x in data.get("notified_ids", []))
    except Exception as e:
        logger.warning(f"讀取節流狀態失敗，視為尚未提醒: {e}")
        return set()


def save_notified_ids(state_file: Path, ids: set, logger) -> None:
    """寫入已提醒票 ID；失敗只記日誌（fail-open）。"""
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(
            json.dumps({"notified_ids": sorted(ids)}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception as e:
        logger.warning(f"寫入節流狀態失敗（下次可能重複提醒）: {e}")


def cleanup_old_state(logger) -> None:
    """清除超過保留期的狀態檔；失敗只記日誌。"""
    try:
        import time
        cutoff = time.time() - STATE_MAX_AGE_SECONDS
        for f in get_state_dir().glob(f"{STATE_FILE_PREFIX}*.json"):
            if f.stat().st_mtime < cutoff:
                f.unlink()
    except Exception as e:
        logger.warning(f"清理過期節流狀態失敗: {e}")


def record_new_tickets(hook_input: dict, logger) -> None:
    """把本 session 尚未記過的票號寫入併送狀態檔；寫入成功才記入 notified。"""
    tickets = scan_tickets(logger)
    if not tickets:
        logger.info("無 context 敏感的待執行 Ticket")
        return
    session_id = str(hook_input.get("session_id") or "")
    state_file = state_file_for(session_id)
    notified = load_notified_ids(state_file, logger) if session_id else set()
    new_ids = [str(t["id"]) for t in tickets if str(t["id"]) not in notified]
    if not new_ids:
        logger.info("清單無新增票，本 session 已記過")
        return
    if not record_signal(hook_input, logger, tickets=new_ids):
        return
    save_notified_ids(state_file, notified | set(new_ids), logger)
    cleanup_old_state(logger)
    logger.info(f"已記錄 {len(new_ids)} 個票號: {', '.join(new_ids)}")


def main() -> int:
    """主入口點。"""
    logger = setup_hook_logging("session-experience-persistence-reminder")

    try:
        logger.info("Session 經驗持久化記錄 Hook 啟動")

        hook_input = read_json_from_stdin(logger) or {}

        if hook_input.get("stop_hook_active"):
            logger.info("stop_hook_active 為真，不記錄")
        else:
            record_new_tickets(hook_input, logger)

        print(json.dumps({"suppressOutput": True}))
        logger.info("Hook 執行完成")
        return 0

    except Exception as e:
        logger.critical(f"Hook 主程序執行錯誤: {e}", exc_info=True)
        print(json.dumps({"suppressOutput": True}))
        return 0


if __name__ == "__main__":
    sys.exit(run_hook_safely(main, "session-experience-persistence-reminder"))

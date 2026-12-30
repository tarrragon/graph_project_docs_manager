"""sync-pull 衝突標記殘留掃描（可重用模組）。

本模組提供「pull 同步範圍內的正式檔是否殘留三方合併衝突標記」的唯一判準，
供 sync-claude-pull.py 收尾掃描與 SessionStart hook 共用，避免兩處各寫一份判準。

範圍判準：只掃 pull 會寫入的檔案。走訪時套用與 pull 主同步迴圈相同的跳過規則
（REMOTE_ONLY 名稱、符號連結、should_exclude_on_pull），在下探前剪枝。
hook-logs、.sync-conflicts 等非同步範圍內容即使含標記字樣也不計入，
否則成功的 pull 會因與同步無關的日誌內容而 exit 1（tarrragon/claude#88）。

匯入方式（呼叫端需先把 .claude/ 加入 sys.path）：

    from lib.sync_conflict_residue import scan_conflict_marker_residue

本模組不依賴 pull 的執行狀態（不需 clone、不讀 .sync-state.json）；唯一的寫入是
增量掃描呼叫端指定的狀態檔。
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import time
from pathlib import Path

from lib.sync_exclude_manifest import should_exclude_on_pull

# 三方合併衝突暫存目錄（local-only，不推送）。sync-claude-pull.py 由此匯入。
SYNC_CONFLICTS_DIR = ".sync-conflicts"

# 遠端 repo 專有：存在於遠端但 pull 不複製到本地 .claude/ 的名稱
# （project-templates 由特例函式複製到專案根目錄，不進 .claude/）。
# sync-claude-pull.py 由此匯入，維持單一定義。
REMOTE_ONLY = frozenset({".git", "project-templates"})

# 衝突標記行首樣式：git merge-file 產出的開頭與結尾標記（附標籤），不含 "======="
# ——後者單獨出現時可能與 markdown 分隔線等合法內容混淆。要求行首出現，避免命中
# 原始碼或文件中以字串字面描述標記格式的散文（非行首出現）。
# commands/sync-pull.md「衝突標記歸零驗證」手動 grep 步驟使用同一樣式。
CONFLICT_MARKER_LINE_RE = re.compile(r"^(?:<<<<<<< |>>>>>>> )", re.MULTILINE)

# 增量掃描狀態檔的格式版本；格式或判準改變時加一，舊檔即視為不可用而全量掃描
SCAN_STATE_VERSION = 1


LINK_UNREADABLE = "（讀取失敗）"


def _is_junction(path: Path) -> bool:
    """Windows junction；Python 3.11 沒有 Path.is_junction，改看 reparse tag。"""
    if hasattr(path, "is_junction"):
        return path.is_junction()
    try:
        tag = getattr(os.lstat(path), "st_reparse_tag", None)
    except (FileNotFoundError, NotADirectoryError):
        return False  # 路徑不存在，與 Path.is_junction 相同，不是錯誤
    return tag is not None and tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)


def link_target(path: Path) -> str | None:
    """path 是連結（含 Windows junction）時回傳目標，不是連結回 None；讀不到時視為連結。"""
    try:
        if path.is_symlink() or _is_junction(path):
            return os.readlink(path)
    except OSError as exc:
        sys.stderr.write(f"[sync-pull] 無法判斷是否為連結，視為連結: {path}: {exc}\n")
        return LINK_UNREADABLE
    return None


def first_link(claude_dir: Path, rel: Path) -> tuple[str, str] | None:
    """由 .claude 的下一層往下找第一個連結，回傳 (相對路徑, 目標)。"""
    current = claude_dir
    for part in rel.parts:
        current = current / part
        target = link_target(current)
        if target is not None:
            return current.relative_to(claude_dir).as_posix(), target
    return None


def is_outside_pull_scope(item: Path, rel: Path) -> bool:
    """判斷項目是否在 pull 同步範圍之外（pull 不會寫入它）。

    參數:
        item: 項目的絕對路徑（檢查符號連結用）
        rel: 項目相對 claude_dir 的路徑

    傳回:
        bool: True 表示 pull 不會寫入此項目，掃描應跳過
    """
    return (
        item.name in REMOTE_ONLY
        or link_target(item) is not None
        or should_exclude_on_pull(rel)
    )


def _iter_pull_scope_files(claude_dir: Path):
    """走訪 claude_dir 下 pull 同步範圍內的一般檔案，排除目錄在下探前剪枝。"""
    for dirpath, dirnames, filenames in os.walk(claude_dir):
        base = Path(dirpath)
        dirnames[:] = [
            name
            for name in dirnames
            if not is_outside_pull_scope(base / name, (base / name).relative_to(claude_dir))
        ]
        for filename in filenames:
            path = base / filename
            rel = path.relative_to(claude_dir)
            if is_outside_pull_scope(path, rel) or not path.is_file():
                continue
            yield path, rel


def scan_conflict_marker_residue(claude_dir: Path) -> list[str]:
    """掃描 pull 同步範圍內的正式檔是否殘留三方合併衝突標記。

    Why：apply_upstream_delta 的 conflicts 清單只記錄本次已知的衝突，不涵蓋人工
    手動合併（commands/sync-pull.md 選項「手動合併」）誤把標記寫回正式檔的情境。
    本函式對檔案系統終態逐字掃描，作為簿記之外的獨立驗證。

    只掃描可解碼為 UTF-8 的文字檔；二進位或其他編碼視為不適用而略過
    （掃描對象為文字型框架檔）。

    參數:
        claude_dir: .claude 目錄路徑

    傳回:
        list[str]: 命中檔案相對 claude_dir 的路徑（以 "/" 分隔），已排序；
            claude_dir 不存在時回空清單
    """
    hits: list[str] = []
    if not claude_dir.is_dir():
        return hits
    for path, rel in _iter_pull_scope_files(claude_dir):
        if _has_conflict_marker(path):
            hits.append(rel.as_posix())
    return sorted(hits)


def _has_conflict_marker(path: Path) -> bool | None:
    """檔案含衝突標記回 True、不含或非 UTF-8 回 False、讀取失敗回 None。"""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return False  # 二進位或其他編碼：不屬掃描對象
    except OSError:
        return None  # 讀取失敗：全量掃描略過；增量掃描不記為已讀，下次重試
    return CONFLICT_MARKER_LINE_RE.search(text) is not None


def _load_scan_state(state_path: Path, logger) -> dict[str, list[int]]:
    """讀回上次掃描確認無標記的檔案簽章；不存在、損毀、版本或格式不符時回空 dict（即全量掃描）。"""
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state["version"] == SCAN_STATE_VERSION and isinstance(state["clean"], dict):
            return state["clean"]
        reason = "版本或格式不符"
    except FileNotFoundError:
        logger.info("掃描狀態檔不存在，全量掃描: %s", state_path)
        return {}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        reason = f"{type(exc).__name__}: {exc}"
    logger.warning("掃描狀態檔不可用，全量掃描（%s）: %s", reason, state_path)
    return {}


def _save_scan_state(state_path: Path, clean: dict[str, list[int]], logger) -> None:
    """以暫存檔加 os.replace 寫入，並行 session 不會讀到半份；失敗只回報，下次多讀檔。"""
    tmp_path = state_path.with_name(f"{state_path.name}.{os.getpid()}.tmp")
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(
            json.dumps({"version": SCAN_STATE_VERSION, "clean": clean}), encoding="utf-8")
        os.replace(tmp_path, state_path)
    except OSError as exc:
        message = f"掃描狀態檔寫入失敗，下次會重讀本次讀過的檔: {exc}"
        logger.warning(message)
        sys.stderr.write(f"[sync-conflict-residue] {message}\n")


def scan_changed_conflict_marker_residue(
    claude_dir: Path, state_path: Path, logger
) -> tuple[list[str], int]:
    """只讀上次確認無標記之後變動過的檔案，回傳（命中清單, 本次讀檔數）。

    走訪範圍與判準同 scan_conflict_marker_residue。以每檔的（mtime_ns, ctime_ns,
    size）與上次是否相同判定變動，不用單一時間點：解壓縮、保留時間的複製與搬移會讓
    新內容帶著較舊的 mtime，排除清單改變也會讓舊檔第一次進入範圍。含標記或讀取失敗
    的檔不記入狀態，所以下次一定重讀，未處理的殘留會持續回報。
    """
    if not claude_dir.is_dir():
        return [], 0
    previous = _load_scan_state(state_path, logger)
    clean: dict[str, list[int]] = {}
    hits: list[str] = []
    read_count = 0
    for path, rel in _iter_pull_scope_files(claude_dir):
        name = rel.as_posix()
        try:
            info = path.stat()  # 先取簽章再讀內容：兩者之間的改動留給下次
        except OSError:
            continue  # 走訪後被刪除
        signature = [info.st_mtime_ns, info.st_ctime_ns, info.st_size]
        if previous.get(name) != signature:
            read_count += 1
            found = _has_conflict_marker(path)
            if found is None:
                continue
            if found:
                hits.append(name)
                continue
        clean[name] = signature
    if clean != previous:
        _save_scan_state(state_path, clean, logger)
    return sorted(hits), read_count


def detect_conflict_residue(
    claude_dir: Path, before_time: float | None = None
) -> list[str]:
    """列出 .sync-conflicts/ 中 mtime 早於 before_time 的既有殘留檔。

    背景：前次 pull 的衝突副本若未處理即殘留，下次 pull 的新衝突會與舊殘留混雜，
    無人能分辨哪些已處理。pull 開始時以 mtime 早於本次執行時間為判準列出殘留，
    讓未處理衝突在新衝突寫入前可見；SessionStart hook 以預設值呼叫，列出全部。

    參數:
        claude_dir: .claude 目錄路徑
        before_time: 截止時間戳（epoch 秒），預設取呼叫當下時間。
                     mtime 早於此值者視為殘留。

    傳回:
        list[str]: 殘留檔相對 .sync-conflicts/ 的路徑清單（排除 .gitignore），已排序
    """
    conflicts_dir = claude_dir / SYNC_CONFLICTS_DIR
    if not conflicts_dir.is_dir():
        return []
    if before_time is None:
        before_time = time.time()
    residue: list[str] = []
    for item in sorted(conflicts_dir.rglob("*")):
        if not item.is_file() or item.is_symlink() or item.name == ".gitignore":
            continue
        try:
            mtime = item.stat().st_mtime
        except OSError:
            # 讀不到 mtime 視為殘留（寧可多警告，不靜默漏報）
            residue.append(str(item.relative_to(conflicts_dir)))
            continue
        if mtime < before_time:
            residue.append(str(item.relative_to(conflicts_dir)))
    return residue

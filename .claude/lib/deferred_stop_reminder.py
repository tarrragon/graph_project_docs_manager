"""Stop 記訊號、下一次 UserPromptSubmit 併送的狀態檔。

Why：Stop 的 additionalContext 會使模型多跑一回合；改成 Stop 只記訊號，
下一則 prompt 進來時併成一則注入。

每個 session 四個狀態檔，各只有一個寫入者，因此不需要檔案鎖
（同一事件的 hook 並行執行，單一檔案會後寫蓋掉先寫）：

- eval   : evaluate-session 寫。逐字稿位移、寫入類動作時間與累計數，不清零
- tickets: session-experience-persistence-reminder 寫。已發現的票號
- notices: ticket-md-auto-commit 寫。本輪仍存在的提交問題（鍵對文字），整份覆寫
- sent   : deferred-stop-reminder-inject 寫。評估提示上次送出時間、已送出票號與訊息鍵

介面三個：record_signal、take_due、mark_sent。失敗語意一律 fail-open：
狀態檔損壞或讀不到視為沒有訊號，寫日誌，不拋例外。
"""

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Tuple

from .hook_base import get_project_root, get_shared_state_root
from .session_state_key import session_state_key

EVAL_INTERVAL_SECONDS = 30 * 60
STATE_MAX_AGE_SECONDS = 7 * 24 * 3600
STATE_PREFIX = "deferred-stop-"

_OK = "ok"
_MISSING = "missing"
_CORRUPT = "corrupt"
_UNREADABLE = "unreadable"


class Due(NamedTuple):
    """達標的提示。"""

    eval_due: bool
    tickets: List[str]
    notices: Dict[str, str] = {}  # 唯讀：預設值為各實例共用


def _state_dir() -> Path:
    return get_shared_state_root(get_project_root()) / ".claude" / "hook-state"


def _path(kind: str, key: str) -> Path:
    return _state_dir() / "{}{}-{}.json".format(STATE_PREFIX, kind, key)


def _read(path: Path, logger) -> Tuple[dict, str]:
    """回傳 (資料, 狀態)；非 ok 時資料為空 dict。"""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, _MISSING
    except (OSError, UnicodeDecodeError) as e:
        logger.warning("狀態檔讀不到，視為沒有訊號: {}: {}".format(path.name, e))
        return {}, _UNREADABLE
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("頂層不是物件")
    except ValueError as e:
        logger.warning("狀態檔損壞，視為沒有訊號: {}: {}".format(path.name, e))
        return {}, _CORRUPT
    return data, _OK


def _write(path: Path, data: dict, logger) -> bool:
    """暫存檔加 os.replace；失敗寫日誌回傳 False。"""
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, str(path))
        return True
    except OSError as e:
        logger.warning("狀態檔寫入失敗: {}: {}".format(path.name, e))
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError as cleanup_error:
                logger.info("暫存檔清除失敗: {}".format(cleanup_error))
        return False


def _cleanup(logger) -> None:
    """清除超過保留期的狀態檔。"""
    cutoff = time.time() - STATE_MAX_AGE_SECONDS
    try:
        for f in _state_dir().glob(STATE_PREFIX + "*.json"):
            if f.stat().st_mtime < cutoff:
                f.unlink()
    except OSError as e:
        logger.info("清理過期狀態檔失敗: {}".format(e))


def _record_notices(key: str, notices: Dict[str, str], logger) -> bool:
    """整份覆寫 notices 檔；與舊內容相同（含兩者皆空）時不寫。"""
    path = _path("notices", key)
    previous, status = _read(path, logger)
    if status == _UNREADABLE:
        return False
    if status != _CORRUPT and previous.get("notices", {}) == notices:
        return True
    if not _write(path, {"notices": notices}, logger):
        return False
    _cleanup(logger)
    return True


def record_signal(
    input_data: Optional[dict],
    logger,
    *,
    scan: Optional[Callable[[dict], Optional[dict]]] = None,
    tickets: Optional[Iterable[str]] = None,
    notices: Optional[Dict[str, str]] = None,
) -> bool:
    """記錄訊號。notices 整份覆寫訊息檔；scan 收舊的評估狀態、回傳新狀態
    （None 表示不寫）；否則 tickets 併入票號檔。

    回傳是否寫入成功（notices 無變化視為成功）。
    """
    key = session_state_key(input_data, logger)
    if key is None:
        return False
    if notices is not None:
        return _record_notices(key, notices, logger)
    path = _path("eval" if scan is not None else "tickets", key)
    previous, status = _read(path, logger)
    if status == _UNREADABLE:
        return False  # 讀不到就不覆寫；損壞則以新狀態覆寫
    try:
        if scan is not None:
            data = scan(previous)
        else:
            known = previous.get("tickets", [])
            data = {"tickets": sorted(set(map(str, known)) | set(map(str, tickets or [])))}
    except OSError as e:
        logger.warning("transcript 讀取失敗，略過記錄: {}".format(e))
        return False
    except (ValueError, TypeError) as e:
        logger.warning("狀態檔欄位無法使用，略過記錄: {}: {}".format(path.name, e))
        return False
    if data is None or not _write(path, data, logger):
        return False
    _cleanup(logger)
    return True


def take_due(input_data: Optional[dict], logger, now: Optional[float] = None) -> Optional[Due]:
    """比對四個狀態檔，回傳達標的提示；沒有達標回傳 None。"""
    key = session_state_key(input_data, logger)
    if key is None:
        return None
    now = time.time() if now is None else now
    evaluation, _ = _read(_path("eval", key), logger)
    found, _ = _read(_path("tickets", key), logger)
    noticed, _ = _read(_path("notices", key), logger)
    sent, sent_status = _read(_path("sent", key), logger)
    if sent_status == _UNREADABLE:
        return None
    try:
        if sent_status == _CORRUPT:
            # 本支是 sent 檔唯一寫入者：以「現有訊號視為已送出」重建，本次不輸出
            rebuilt = {
                "eval_sent_at": now,
                "sent_tickets": found.get("tickets", []),
                "sent_notices": sorted(noticed.get("notices", {})),
            }
            _write(_path("sent", key), rebuilt, logger)
            return None
        last_write = evaluation.get("last_write_at")
        last_sent = sent.get("eval_sent_at")
        eval_due = last_write is not None and (
            last_sent is None
            or (last_write > last_sent and now - last_sent >= EVAL_INTERVAL_SECONDS)
        )
        done = set(sent.get("sent_tickets", []))
        pending = [t for t in found.get("tickets", []) if t not in done]
        told = set(sent.get("sent_notices", []))
        notices = {
            k: v for k, v in noticed.get("notices", {}).items() if k not in told
        }
    except (TypeError, AttributeError) as e:
        logger.warning("狀態檔欄位型別錯誤，視為沒有訊號: {}".format(e))
        return None
    if not eval_due and not pending and not notices:
        return None
    return Due(eval_due, pending, notices)


def mark_sent(input_data: Optional[dict], logger, due: Due, now: Optional[float] = None) -> bool:
    """標記已送出；回傳 False 時呼叫端不得輸出（否則下一則會重送）。"""
    key = session_state_key(input_data, logger)
    if key is None:
        return False
    path = _path("sent", key)
    sent, status = _read(path, logger)
    if status in (_UNREADABLE, _CORRUPT):
        return False
    if due.eval_due:
        sent["eval_sent_at"] = time.time() if now is None else now
    sent["sent_tickets"] = sorted(set(sent.get("sent_tickets", [])) | set(due.tickets))
    sent["sent_notices"] = sorted(set(sent.get("sent_notices", [])) | set(due.notices))
    return _write(path, sent, logger)

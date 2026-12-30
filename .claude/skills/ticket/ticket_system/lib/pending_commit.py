"""自動提交最終失敗時的接手標記（pending commit）。

寫入端（CLI 的提交失敗分支）留下標記，Stop hook（ticket-md-auto-commit）依標記
兜底提交後刪除。標記放在 git common dir 的 ``ticket-pending/``：跨 worktree 共用
且不入庫。讀改寫與刪除以該目錄的 ``.lock`` 互斥（取不到鎖時寫入照做、刪除與改寫
不做）；內容損毀的標記改名為 ``<原名>.bad``。

``kind=index-sync`` 是另一種標記：提交已成功、共用 index 同步失敗，只需重做同步
（``git_ops.resync_pending_index``），不可拿去提交。

模組層級只用標準函式庫（``filelock`` 延遲匯入）：Stop hook 的 uv script 環境沒有
skill 的全部第三方相依。``classify_paths`` 在 git 查詢失敗時拋 ``OSError``，由呼叫端
保留標記；其餘函式不拋例外，失敗寫 stderr。
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

KIND_COMMIT = "commit"
KIND_INDEX_SYNC = "index-sync"
_DIR_NAME = "ticket-pending"
_GIT_TIMEOUT = 10
_LOCK_NAME = ".lock"
_LOCK_TIMEOUT = 5.0
_DAMAGED_SUFFIX = ".bad"
_REQUIRED_KEYS = ("ticket_id", "repo", "paths")

# 測試 seam：None 走 git common dir；非 None 時作為標記目錄（conftest 導向 tmp）。
_PENDING_DIR: Optional[str] = None


def _warn(message: str) -> None:
    sys.stderr.write(f"[WARNING] {message}\n")


def _git(cwd: Optional[str], *args: str) -> str:
    """回傳 stdout；非 0 結束碼拋 OSError（含 cwd 不存在）。"""
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=_GIT_TIMEOUT,
    )
    if result.returncode != 0:
        raise OSError(result.stderr.strip() or f"git {args[0]} 失敗")
    return result.stdout


def _marker_dir(cwd: Optional[str]) -> Path:
    if _PENDING_DIR is not None:
        return Path(_PENDING_DIR)
    common = _git(cwd, "rev-parse", "--git-common-dir").strip()
    return Path(os.path.abspath(os.path.join(cwd or os.getcwd(), common))) / _DIR_NAME


def _merge_text(old: str, new: str) -> str:
    """相同的行只留一份；old 為空時保留 new 原樣（含空行）。"""
    if not old or not new:
        return old or new
    known = set(old.splitlines())
    added = [ln for ln in new.splitlines(keepends=True) if ln.strip() and ln.rstrip("\n") not in known]
    return old + "".join(added)


def _current_session_id() -> str:
    try:
        from .lease import resolve_current_session_id

        return resolve_current_session_id() or ""
    except Exception as exc:  # session 歸屬取不到時仍須留標記
        _warn(f"接手標記無法解析 session_id：{exc}")
        return ""


@contextmanager
def _marker_lock(directory: Path) -> Iterator[bool]:
    """標記目錄的互斥鎖；yield 是否取得。取不到時寫 stderr，由呼叫端決定做不做。"""
    lock = None
    try:
        from filelock import FileLock

        directory.mkdir(parents=True, exist_ok=True)
        candidate = FileLock(str(directory / _LOCK_NAME), timeout=_LOCK_TIMEOUT)
        candidate.acquire()
        lock = candidate
    except Exception as exc:  # 匯入失敗、逾時、權限：一律視為未取得
        _warn(f"取不到接手標記鎖（{directory}）：{type(exc).__name__}: {exc}")
    try:
        yield lock is not None
    finally:
        if lock is not None:
            lock.release()


def _content_sha(path: str) -> Optional[str]:
    """檔案內容的 sha256；不存在回傳 None。其他讀取錯誤拋 OSError。"""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def _record_content(paths: Sequence[str]) -> Dict[str, Optional[str]]:
    recorded: Dict[str, Optional[str]] = {}
    for path in paths:
        try:
            recorded[path] = _content_sha(path)
        except OSError as exc:  # 讀不到不記錄（按舊標記處理），不可因此不留標記
            _warn(f"接手標記無法記錄檔案內容（{path}）：{exc}")
    return recorded


def _store(target: Path, data: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)


def _merged_fields(
    old: dict,
    absolute: List[str],
    append_lines: Dict[str, str],
    added_paths: Sequence[str],
) -> dict:
    """舊標記（無則空 dict）與本次內容合併出的路徑類欄位。"""
    lines: Dict[str, str] = dict(old.get("append_lines", {}))
    for path, text in append_lines.items():
        key = os.path.abspath(str(path))
        lines[key] = _merge_text(lines.get(key, ""), text)
    data = {
        "paths": list(dict.fromkeys([*old.get("paths", []), *absolute])),
        "append_lines": lines,
        "content_sha": {**old.get("content_sha", {}), **_record_content(absolute)},
    }
    added = list(dict.fromkeys([
        *old.get("added_paths", []),
        *(os.path.abspath(str(p)) for p in added_paths),
    ]))
    if added:
        data["added_paths"] = added
    return data


def write(
    ticket_id: str,
    paths: Sequence[str],
    message: str,
    append_lines: Optional[Dict[str, str]] = None,
    kind: str = KIND_COMMIT,
    repo: Optional[str] = None,
    added_paths: Sequence[str] = (),
) -> bool:
    """寫入或合併一筆標記；回傳是否寫入成功。

    所屬 repo 由 ``repo`` 指定；未給時依 ``paths`` 第一項的目錄解析（該目錄須存在）。
    同名標記屬另一個 checkout 時改用帶 repo 摘要的檔名，不合併。
    ``added_paths`` 為提交前 HEAD 沒有的路徑，與舊標記取聯集。
    """
    try:
        absolute = [os.path.abspath(str(p)) for p in paths]
        cwd = repo or os.path.dirname(absolute[0])
        repo = _git(cwd, "rev-parse", "--show-toplevel").strip()
        directory = _marker_dir(cwd)
        # 取不到鎖仍寫入：寧可承擔併行覆蓋，不可不留標記
        with _marker_lock(directory):
            target = directory / f"{ticket_id}-{kind}.json"
            old = _read(target) if target.exists() else None
            if old and old["repo"] != repo:
                digest = hashlib.sha1(repo.encode("utf-8")).hexdigest()[:8]
                target = directory / f"{ticket_id}-{digest}-{kind}.json"
                old = _read(target) if target.exists() else None
            data = _merged_fields(old or {}, absolute, append_lines or {}, added_paths)
            data.update(
                ticket_id=ticket_id, kind=kind, repo=repo,
                session_id=_current_session_id(),
                created_at=datetime.now(timezone.utc).isoformat(),
            )
            # index-sync 不寫 message：不認得 kind 的舊版讀取端會因缺欄位拒收，
            # 不會把它當成待提交標記而提交工作區現況
            if kind != KIND_INDEX_SYNC:
                data["message"] = message
            _store(target, data)
        return True
    except (OSError, IndexError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        _warn(f"接手標記寫入失敗（{ticket_id}）：{exc}")
        return False


def _quarantine(path: Path, reason: str) -> None:
    """損毀標記改名（列舉只認 ``*.json``），之後不再回報。"""
    target = path.with_name(path.name + _DAMAGED_SUFFIX)
    try:
        os.replace(path, target)
    except OSError as exc:
        _warn(f"接手標記內容損毀（{path}：{reason}），改名失敗：{exc}")
        return
    _warn(f"接手標記內容損毀，已改名為 {target}：{reason}")


def _read(path: Path) -> Optional[dict]:
    """讀一筆標記；讀不到（保留）或內容損毀（改名）回傳 None 並寫 stderr。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:  # 權限等可能是暫時性原因
        _warn(f"接手標記讀取失敗（{path}）：{exc}")
        return None
    except ValueError as exc:
        _quarantine(path, str(exc))
        return None
    required = _REQUIRED_KEYS
    if isinstance(data, dict) and data.get("kind") != KIND_INDEX_SYNC:
        required = (*required, "message")
    if not isinstance(data, dict) or any(not data.get(k) for k in required):
        _quarantine(path, "缺少必要欄位")
        return None
    return data


def list_markers(cwd: Optional[str] = None) -> List[Tuple[Path, dict]]:
    """列舉可讀的標記；目錄不存在或不在 repo 時回傳空清單。"""
    try:
        directory = _marker_dir(cwd)
        files = sorted(directory.glob("*.json"))
    except (OSError, subprocess.SubprocessError) as exc:
        _warn(f"接手標記讀取失敗：{exc}")
        return []
    loaded = ((path, _read(path)) for path in files)
    return [(path, data) for path, data in loaded if data is not None]


def _unlink(path: Path) -> bool:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as exc:
        _warn(f"接手標記刪除失敗（{path}）：{exc}")
        return False
    return True


def delete(path: Path, expected: Optional[dict] = None) -> bool:
    """刪除標記；回傳是否已刪除。

    給 ``expected`` 時在鎖內重讀，內容相同才刪（處理期間被寫入新內容者保留）。
    """
    if expected is None:
        return _unlink(path)
    path = Path(path)
    with _marker_lock(path.parent) as locked:
        if not locked:
            return False
        if path.exists() and _read(path) != expected:
            return False
        return _unlink(path)


def narrow(
    path: Path, expected: dict, paths: Sequence[str], append_lines: Dict[str, str]
) -> bool:
    """標記內容仍等於 ``expected`` 時改成只剩 ``paths`` 與 ``append_lines``。"""
    path = Path(path)
    with _marker_lock(path.parent) as locked:
        if not locked or not path.exists() or _read(path) != expected:
            return False
        data = {**expected, "paths": list(paths), "append_lines": dict(append_lines)}
        if "content_sha" in data:
            data["content_sha"] = {
                k: v for k, v in data["content_sha"].items() if k in data["paths"]
            }
        try:
            _store(path, data)
        except OSError as exc:
            _warn(f"接手標記改寫失敗（{path}）：{exc}")
            return False
        return True


def _relative(repo: str, path: str) -> str:
    """repo 相對路徑；只解析目錄部分的 symlink（檔案本身可能是 symlink 或不存在）。"""
    real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
    return os.path.relpath(real, os.path.realpath(repo)).replace(os.sep, "/")


def _classify_one(repo: str, path: str, marker: dict) -> Optional[str]:
    """單一路徑的類別：committable / recorded / changed；無事可做回傳 None。"""
    relative = _relative(repo, path)
    entry = _git(repo, "ls-tree", "HEAD", "--", relative).split()
    recorded_sha = marker.get("content_sha", {})
    if not os.path.isfile(path):
        if not entry:
            return None
        # 標記時已不存在（或舊標記沒有紀錄）才把刪除當成本次寫入
        return "committable" if recorded_sha.get(path) is None else "changed"
    if entry and _git(repo, "hash-object", f"--path={relative}", path).strip() == entry[2]:
        return "recorded"
    if path in recorded_sha and recorded_sha[path] != _content_sha(path):
        return "changed"
    return "committable"


def classify_paths(marker: dict) -> Tuple[List[str], List[str], List[str]]:
    """將標記的整檔路徑分為（可提交, 已入庫, 標記後被改動）。

    git 查詢或讀檔失敗拋 ``OSError``（含逾時），呼叫端保留標記。
    """
    groups: Dict[str, List[str]] = {"committable": [], "recorded": [], "changed": []}
    for path in marker["paths"]:
        try:
            kind = _classify_one(marker["repo"], path, marker)
        except subprocess.SubprocessError as exc:
            raise OSError(str(exc)) from exc
        if kind:
            groups[kind].append(path)
    return groups["committable"], groups["recorded"], groups["changed"]


def settle_after_commit(ticket_id: str, committed: Sequence[str]) -> None:
    """提交成功後清掉同票、內容已全數入庫的 commit 標記。不拋例外。"""
    try:
        absolute = [os.path.abspath(str(p)) for p in committed]
        cwd = os.path.dirname(absolute[0])
        covered = {os.path.realpath(p) for p in absolute}
        for path, marker in list_markers(cwd=cwd):
            if marker.get("kind") == KIND_INDEX_SYNC or marker["ticket_id"] != ticket_id:
                continue
            if not {os.path.realpath(p) for p in marker["paths"]} <= covered:
                continue
            lines = marker.get("append_lines") or {}
            if any(unrecorded_lines(marker["repo"], p, t) for p, t in lines.items()):
                continue
            delete(path, expected=marker)
    except Exception as exc:  # 提交已成功，清理失敗不得使呼叫端失敗
        _warn(f"接手標記清理失敗（{ticket_id}）：{type(exc).__name__}: {exc}")


def unrecorded_lines(repo: str, path: str, text: str) -> str:
    """剔除 HEAD 版本已有的行；沒有非空白行剩下時回傳空字串。

    使用者照補救指令整檔提交後，不剔除會再插入一次同一行。沒有任何行被剔除時
    原樣回傳（保留日期區塊的空行）。
    """
    try:
        relative = os.path.relpath(path, repo).replace(os.sep, "/")
        head = set(_git(repo, "show", f"HEAD:{relative}").splitlines())
    except (OSError, ValueError, subprocess.SubprocessError):
        return text  # HEAD 沒有此檔
    meaningful = [ln for ln in text.splitlines(keepends=True) if ln.strip()]
    remaining = [ln for ln in meaningful if ln.rstrip("\n") not in head]
    if len(remaining) == len(meaningful):
        return text
    return "".join(remaining)

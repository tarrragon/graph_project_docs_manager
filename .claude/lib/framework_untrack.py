"""
判定一個提交是否「只停止追蹤框架檔」（框架改為不進版控時的遷移提交）。

供 git 原生 reference-transaction 守衛使用：符合時，被移除的 `.claude/` 檔案
自掃描清單移除，不算在保護分支上刪除框架檔。任一項不符即整個提交不放行，
避免「停止追蹤」與「真的刪除或修改」混在同一個提交裡過關。

被移除的檔須由 `.claude/.gitignore` 涵蓋（`git check-ignore`），否則視為可能是
專案自建檔。接不住的情形：清單以整個目錄列條目，產生清單時漏了自建檔的 `!`
例外（或例外寫在被整個排除的目錄下而無效），該檔會被目錄條目涵蓋而放行；
靠清單產生端的例外產生與遷移時的人工核對。
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List, Optional, Set, Tuple

# 忽略清單首行的工具標頭；提交中沒有帶此標頭的清單就不是遷移。
HEADER_PREFIX = "# claude-framework "

_FRAMEWORK_DIR = ".claude"
_IGNORE_FILE = ".claude/.gitignore"
_STATUS_DELETED = "D"
_GIT_TIMEOUT_SECONDS = 30
_MAX_LISTED_REASONS = 20

_REASON_OTHER_CHANGE = "同一提交有新增或修改"
_REASON_MISSING = "磁碟上沒有這個檔"
_REASON_DIFFERENT = "磁碟內容與原本追蹤的不同"
_REASON_IGNORE_DIFFERS = "忽略清單與提交內容不同"
_REASON_NOT_COVERED = "忽略清單沒有這個檔，可能是專案自建檔"

_REJECTION_HEADER = (
    "[停止追蹤框架檔] 未放行。同一提交對 .claude/ 只能有停止追蹤與忽略清單，"
    "而且每個檔都要在磁碟上、內容不變。不符的項目："
)


def untrack_only(
    project_root: Path, parent: Optional[str], commit: str
) -> Tuple[Set[str], List[str]]:
    """回傳（放行的刪除路徑集合, 不放行的原因清單）。

    不是遷移（根提交、沒有刪除項、忽略清單無工具標頭）時兩者皆空，照一般規則。
    是遷移但有任一項不符時，集合為空、原因非空。無法判定時同樣不放行。
    """
    try:
        return _judge(project_root, parent, commit)
    except Exception as exc:  # noqa: BLE001 — 守衛頂層是 fail-open，這裡必須轉成不放行
        message = " ".join(str(exc).split())
        return set(), [f"無法判定：{message}"]


def format_rejection(reasons: List[str]) -> str:
    """附在阻擋訊息尾端的文字，最多列 _MAX_LISTED_REASONS 項。"""
    lines = [_REJECTION_HEADER]
    lines += [f"  - {reason}" for reason in reasons[:_MAX_LISTED_REASONS]]
    extra = len(reasons) - _MAX_LISTED_REASONS
    if extra > 0:
        lines.append(f"  …另有 {extra} 項")
    return "\n".join(lines) + "\n"


def _git(
    args: List[str], project_root: Path, stdin: Optional[bytes] = None,
    ok_codes: Tuple[int, ...] = (0,),
) -> bytes:
    """執行 git 並回傳原始 stdout；結束碼不在 ok_codes 時丟 RuntimeError。"""
    result = subprocess.run(
        ["git", "--no-optional-locks", *args], cwd=str(project_root), input=stdin,
        capture_output=True, timeout=_GIT_TIMEOUT_SECONDS,
    )
    if result.returncode not in ok_codes:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {args[0]} 結束碼 {result.returncode}：{detail}")
    return result.stdout


def _changes(project_root: Path, parent: str, commit: str) -> List[Tuple[str, str, str]]:
    """.claude/ 下的變更清單：（狀態, 原 blob, 路徑）。"""
    out = _git(["diff", "--raw", "--no-renames", "--no-abbrev", "-z",
                parent, commit, "--", _FRAMEWORK_DIR], project_root)
    fields = out.split(b"\0")[:-1]
    changes = []
    for meta, raw_path in zip(fields[::2], fields[1::2]):
        _old_mode, _new_mode, old_sha, _new_sha, status = meta.decode("ascii").split()
        changes.append((status, old_sha, raw_path.decode("utf-8", errors="surrogateescape")))
    return changes


def _tool_ignore_blob(project_root: Path, commit: str) -> Optional[str]:
    """提交內帶工具標頭的忽略清單 blob；沒有回 None。標頭取自提交本身，不讀磁碟。"""
    entry = _git(["ls-tree", commit, "--", _IGNORE_FILE], project_root)
    if not entry:
        return None
    blob = entry.split()[2].decode("ascii")
    content = _git(["cat-file", "blob", blob], project_root)
    return blob if content.startswith(HEADER_PREFIX.encode("utf-8")) else None


def _uncovered(project_root: Path, paths: List[str]) -> List[str]:
    """paths 中未由 .claude/.gitignore 涵蓋者（沒命中、命中 `!` 例外、來源是別的忽略檔）。

    `-n` 讓沒命中的路徑也輸出一筆，筆數才能核對；結束碼 1 是沒有任何命中。
    """
    stdin = "".join(f"{path}\0" for path in paths).encode("utf-8", errors="surrogateescape")
    out = _git(["check-ignore", "--no-index", "-v", "-n", "-z", "--stdin"],
               project_root, stdin, ok_codes=(0, 1))
    fields = out.split(b"\0")[:-1]
    if len(fields) != 4 * len(paths):
        raise RuntimeError(f"check-ignore 筆數不符：預期 {len(paths)}，實得 {len(fields) / 4:g}")
    return [
        path
        for path, source, pattern in zip(paths, fields[::4], fields[2::4])
        if source != _IGNORE_FILE.encode("utf-8") or pattern.startswith(b"!")
    ]


def _disk_hashes(project_root: Path, paths: List[str]) -> List[str]:
    """一次 hash-object 算磁碟內容（套用 autocrlf 等轉換）。"""
    if not paths:
        return []
    if any("\n" in path for path in paths):
        raise RuntimeError("路徑含換行字元")
    stdin = "".join(f"{path}\n" for path in paths).encode("utf-8", errors="surrogateescape")
    hashes = _git(["hash-object", "--stdin-paths"], project_root, stdin).decode("ascii").split()
    if len(hashes) != len(paths):
        raise RuntimeError(f"雜湊筆數不符：預期 {len(paths)}，實得 {len(hashes)}")
    return hashes


def _coverage_reasons(project_root: Path, ignore_blob: str, paths: List[str]) -> List[str]:
    """忽略清單涵蓋判定。check-ignore 讀磁碟，故先確認磁碟清單與提交內容相同。"""
    ignore_file = project_root / _IGNORE_FILE
    if not ignore_file.is_file() or _disk_hashes(project_root, [_IGNORE_FILE]) != [ignore_blob]:
        return [f"{_IGNORE_FILE}（{_REASON_IGNORE_DIFFERS}）"]
    return [f"{path}（{_REASON_NOT_COVERED}）" for path in _uncovered(project_root, paths)]


def _judge(
    project_root: Path, parent: Optional[str], commit: str
) -> Tuple[Set[str], List[str]]:
    if parent is None:
        return set(), []
    changes = _changes(project_root, parent, commit)
    removed = [(sha, path) for status, sha, path in changes if status == _STATUS_DELETED]
    if not removed:
        return set(), []
    ignore_blob = _tool_ignore_blob(project_root, commit)
    if ignore_blob is None:
        return set(), []

    reasons = [
        f"{path}（{_REASON_OTHER_CHANGE}）"
        for status, _sha, path in changes
        if status != _STATUS_DELETED and path != _IGNORE_FILE
    ]
    reasons += _coverage_reasons(project_root, ignore_blob, [path for _sha, path in removed])
    on_disk = []
    for sha, path in removed:
        file = project_root / path
        if file.is_symlink() or not file.is_file():
            reasons.append(f"{path}（{_REASON_MISSING}）")
        else:
            on_disk.append((sha, path))
    hashes = _disk_hashes(project_root, [path for _sha, path in on_disk])
    reasons += [
        f"{path}（{_REASON_DIFFERENT}）"
        for (sha, path), disk_sha in zip(on_disk, hashes)
        if sha != disk_sha
    ]
    if reasons:
        return set(), reasons
    return {path for _sha, path in removed}, []

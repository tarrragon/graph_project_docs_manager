#!/usr/bin/env python3
"""框架檔不進版控的專案：建立 worktree 時帶入框架檔，移除前找出改過或新增的框架檔。

適用條件（framework_untracked）：主 checkout 有 .claude/VERSION 且它不受 git 追蹤。
框架檔的範圍與平台的 worktree 複製相同：被忽略，且符合專案根 .worktreeinclude。
git 查詢、讀檔任一失敗都拋 FrameworkCompareUnavailable，不以空清單代替。
"""
import filecmp
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional

_CLAUDE_DIR = str(Path(__file__).resolve().parents[3])
if _CLAUDE_DIR not in sys.path:
    sys.path.insert(0, _CLAUDE_DIR)

from lib.sync_exclude_manifest import should_exclude_on_pull  # noqa: E402

COPY_RECORD_NAME = "claude-framework-copy.json"
INCLUDE_FILE_NAME = ".worktreeinclude"
_VERSION_FILE = ".claude/VERSION"
_DEFAULT_TIMEOUT_SECONDS = 60


class FrameworkCompareUnavailable(Exception):
    """框架檔清單或內容讀不到。"""


def _deadline(timeout: Optional[float]) -> float:
    return time.monotonic() + (_DEFAULT_TIMEOUT_SECONDS if timeout is None else timeout)


def _check_deadline(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise FrameworkCompareUnavailable("逾時")


def _git(root: str, deadline: float, *args: str) -> subprocess.CompletedProcess:
    _check_deadline(deadline)
    try:
        return subprocess.run(
            ["git", "-C", root, *args], capture_output=True, timeout=deadline - time.monotonic(),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise FrameworkCompareUnavailable(str(exc)) from exc


def _git_failure(result: subprocess.CompletedProcess) -> FrameworkCompareUnavailable:
    message = result.stderr.decode("utf-8", "replace").strip()
    return FrameworkCompareUnavailable(message or "git 結束碼 {}".format(result.returncode))


def framework_untracked(main: str, timeout: Optional[float] = None) -> bool:
    """主 checkout 裝有框架且框架不受版控。"""
    if not os.path.isfile(os.path.join(main, _VERSION_FILE)):
        return False
    result = _git(main, _deadline(timeout), "ls-files", "--error-unmatch", _VERSION_FILE)
    if result.returncode not in (0, 1):
        raise _git_failure(result)
    return result.returncode == 1


def _ignored_under_claude(checkout: str, deadline: float, exclude_option: str) -> set:
    result = _git(checkout, deadline, "ls-files", "-z", "-o", "-i", exclude_option, "--", ".claude")
    if result.returncode != 0:
        raise _git_failure(result)
    return {os.fsdecode(item) for item in result.stdout.split(b"\0") if item}


def framework_files(checkout: str, include_file: str, timeout: Optional[float] = None) -> List[str]:
    """checkout 內的框架檔（相對 checkout 根的 posix 路徑）。

    include_file 不存在時沒有範圍定義，回全部被忽略的 .claude 檔（同步排除者除外）；
    存在但讀不到則拋 FrameworkCompareUnavailable。
    """
    deadline = _deadline(timeout)
    ignored = {
        rel for rel in _ignored_under_claude(checkout, deadline, "--exclude-standard")
        if not should_exclude_on_pull(Path(rel).relative_to(".claude"))
    }
    if not ignored:
        return []
    try:
        os.stat(include_file)
    except FileNotFoundError:
        return sorted(ignored)
    except OSError as exc:
        raise FrameworkCompareUnavailable(str(exc)) from exc
    included = _ignored_under_claude(checkout, deadline, "--exclude-from={}".format(include_file))
    return sorted(ignored & included)


def _record_path(worktree: str, deadline: float) -> Path:
    result = _git(worktree, deadline, "rev-parse", "--absolute-git-dir")
    if result.returncode != 0:
        raise _git_failure(result)
    return Path(os.fsdecode(result.stdout.rstrip(b"\n"))) / COPY_RECORD_NAME


def _read_record(worktree: str, deadline: float) -> Optional[dict]:
    """複製紀錄；沒有或內容損壞回 None（改以主 checkout 比對，只會多列不會少列）。"""
    path = _record_path(worktree, deadline)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        sys.stderr.write("[WARNING] 框架複製紀錄損壞，改以主 checkout 比對：{}: {}\n".format(path, exc))
        return None
    except OSError as exc:
        raise FrameworkCompareUnavailable(str(exc)) from exc
    return record if isinstance(record, dict) else None


def has_copy_record(worktree: str, timeout: Optional[float] = None) -> bool:
    return _read_record(worktree, _deadline(timeout)) is not None


def _digest(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def copy_framework(main: str, worktree: str) -> Optional[int]:
    """把主 checkout 的框架檔帶進 worktree 並寫複製紀錄；回複製檔數，框架受版控時回 None。

    目的地已存在者與符號連結略過。

    Raises:
        FrameworkCompareUnavailable: 清單讀不到（含缺 .worktreeinclude）
        OSError: 複製或寫紀錄失敗
    """
    if not framework_untracked(main):
        return None
    include_file = os.path.join(main, INCLUDE_FILE_NAME)
    if not os.path.isfile(include_file):
        raise FrameworkCompareUnavailable("缺 {}".format(include_file))
    record = {}
    for rel in framework_files(main, include_file):
        source, target = os.path.join(main, rel), os.path.join(worktree, rel)
        if os.path.islink(source) or os.path.lexists(target):
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(source, target)
        record[rel] = _digest(target)
    path = _record_path(worktree, _deadline(None))
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return len(record)


def _is_modified(worktree: str, main: str, rel: str, record: dict) -> bool:
    path = os.path.join(worktree, rel)
    if os.path.islink(path):
        return False
    try:
        if record.get(rel) == _digest(path):
            return False
        original = os.path.join(main, rel)
        return not (os.path.isfile(original) and filecmp.cmp(path, original, shallow=False))
    except OSError as exc:
        raise FrameworkCompareUnavailable(str(exc)) from exc


def modified_framework_files(worktree: str, main: str, timeout: Optional[float] = None) -> List[str]:
    """移除 worktree 會遺失修改的框架檔。

    列出內容與複製紀錄不同、也與主 checkout 同路徑檔不同者（含兩邊都沒有的新檔）。
    worktree 內少了的檔不列。

    Raises:
        FrameworkCompareUnavailable: 清單或內容讀不到
    """
    deadline = _deadline(timeout)
    if not framework_untracked(main, deadline - time.monotonic()):
        return []
    files = framework_files(worktree, os.path.join(main, INCLUDE_FILE_NAME), deadline - time.monotonic())
    record = _read_record(worktree, deadline) or {}
    modified = []
    for rel in files:
        _check_deadline(deadline)
        if _is_modified(worktree, main, rel, record):
            modified.append(rel)
    return modified

"""複本標籤：新票號 `<標籤>-<流水號>` 的前 3 碼。

標籤存在 git config 的 `ticket.idTag`（--local），每份複本第一次取用時產生一次，
同一 repo 的 linked worktree 共用。格式的唯一定義是 ticket_id_pattern.TICKET_TAG_RE。
"""

import itertools
import os
import secrets
import subprocess
from pathlib import Path

from .ticket_id_pattern import TICKET_TAG_RE

CONFIG_KEY = "ticket.idTag"
_CHARSET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford：無 I L O U
_KEY_MISSING = 1  # git config --get 找不到鍵的結束碼
_TIMEOUT_SEC = 10
# 這些變數優先於 cwd，留著會讀寫到別的 repo；其餘 GIT_ 變數（如以環境傳入的 safe.directory）保留
_REPO_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CONFIG")


class TicketTagError(RuntimeError):
    """標籤讀不到、寫不進去或格式不合。訊息含處置方式。"""


def env_without_repo_location() -> "dict[str, str]":
    """目前環境去掉 repo 定位變數的複本，供以 cwd 指定 repo 的 git 呼叫使用。"""
    return {k: v for k, v in os.environ.items() if k not in _REPO_LOCATION_VARS}


def _git_config(project_root: Path, *args: str) -> "subprocess.CompletedProcess[str]":
    try:
        return subprocess.run(
            ["git", "config", "--local", *args], cwd=str(project_root),
            env=env_without_repo_location(), capture_output=True, text=True, timeout=_TIMEOUT_SEC,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TicketTagError(f"無法執行 git config：{exc}。請確認已安裝 git。") from exc


def valid_tags() -> "list[str]":
    """全部合法標籤。"""
    candidates = ("".join(chars) for chars in itertools.product(_CHARSET, repeat=3))
    return [tag for tag in candidates if TICKET_TAG_RE.match(tag)]


def read_tag(project_root: Path) -> "str | None":
    """讀取標籤；沒有設定時回傳 None，讀取失敗或格式不合時拋 TicketTagError。"""
    result = _git_config(project_root, "--get", CONFIG_KEY)
    if result.returncode == _KEY_MISSING:
        return None
    if result.returncode != 0:
        raise TicketTagError(
            f"{project_root} 讀不到 git 設定：{result.stderr.strip()}。"
            "新票號的標籤存在 git 設定，請在 git repo 內執行，或先執行 git init。"
        )
    tag = result.stdout.strip()
    if not TICKET_TAG_RE.match(tag):
        raise TicketTagError(
            f"git 設定 {CONFIG_KEY} 的值 {tag!r} 不是合法標籤"
            "（3 碼大寫，字母開頭、至少一個數字，不用 I L O U，W 後面不接數字）。"
            f"請執行 git config --local --unset-all {CONFIG_KEY} 後重跑，會重新產生。"
        )
    return tag


def get_or_create_tag(project_root: Path) -> str:
    """取得標籤，沒有設定時產生並寫入。"""
    tag = read_tag(project_root)
    if tag is not None:
        return tag
    result = _git_config(project_root, CONFIG_KEY, secrets.choice(valid_tags()))
    if result.returncode != 0:
        raise TicketTagError(f"無法寫入 git 設定 {CONFIG_KEY}：{result.stderr.strip()}")
    # 重讀：兩個行程同時產生時，以最後寫入的為準
    written = read_tag(project_root)
    if written is None:
        raise TicketTagError(f"寫入 git 設定 {CONFIG_KEY} 後讀不到值")
    return written

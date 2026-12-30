#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""框架單檔安裝腳本：依專案 .claude/sync-base.json 鎖定的 commit 安裝框架。

用於還沒有框架的機器，以網址單獨執行，所以只用標準函式庫、不讀同目錄的檔。
本腳本不寫 .claude/；取得鎖定版本後，交給該版的 sync-claude-pull.py --install。
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_URL = "https://github.com/tarrragon/claude.git"
GIT_TIMEOUT_SECONDS = 300
TEMP_PREFIX = "claude-install-"
# 呼叫端（例如 git hook）帶著這些變數時，暫存 clone 的 git 命令會改寫專案的 repo
GIT_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")


class Stop(Exception):
    """執行拉取腳本之前停下；訊息即給使用者的全文。"""


def one_line(text: str) -> str:
    return " ".join(text.split())


def find_project_root() -> Path:
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise Stop("目前目錄不在 git repo 內；請在專案根目錄執行。")
    return Path(result.stdout.strip())


def read_locked_sha(project_root: Path) -> str:
    try:
        text = (project_root / ".claude" / "sync-base.json").read_text(encoding="utf-8")
        data = json.loads(text)
    except (OSError, ValueError) as error:
        raise Stop(f"讀不到 .claude/sync-base.json 的鎖定版本：{error}") from error
    sha = data.get("last_synced_base_sha") if isinstance(data, dict) else None
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise Stop("sync-base.json 的 last_synced_base_sha 不是 40 碼的 commit。")
    return sha


def run_git(args: list[str], failure: str) -> None:
    """執行寫入暫存 clone 的 git 命令；失敗時以 failure 加 git 的錯誤停下。"""
    try:
        result = subprocess.run(
            ["git", *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        raise Stop(f"{failure}超過 {GIT_TIMEOUT_SECONDS} 秒") from error
    if result.returncode != 0:
        raise Stop(f"{failure}{result.stderr}")


def fetch_pull_script(clone_dir: Path, sha: str) -> Path:
    run_git(
        ["clone", "-q", "-c", "core.autocrlf=false", "--filter=blob:none",
         "--no-checkout", REPO_URL, str(clone_dir)],
        "取得框架失敗，未改動任何檔：",
    )
    run_git(
        ["-C", str(clone_dir), "checkout", "-q", "--detach", sha],
        f"鎖定的上游 commit {sha[:12]} 取不到，未改動任何檔，也不改裝最新版：",
    )
    script = clone_dir / "scripts" / "sync-claude-pull.py"
    if not script.is_file() or b"--install" not in script.read_bytes():
        raise Stop(
            "鎖定的版本早於 3.12.0，沒有安裝模式；先在已安裝的機器把專案升到 3.12.0 以後。"
        )
    return script


def _clear_readonly(function, path, _exc_info) -> None:
    """Windows 的 git 物件檔是唯讀，需解除後才刪得掉。"""
    try:
        os.chmod(path, stat.S_IWRITE)
        function(path)
    except OSError as error:
        sys.stderr.write(f"[install-framework] 暫存檔未刪除：{path}（{error}）\n")


def install() -> int:
    """回傳拉取腳本的結束碼。"""
    for name in GIT_LOCATION_VARS:  # 拉取腳本的 git 命令也不得繼承
        os.environ.pop(name, None)
    project_root = find_project_root()
    sha = read_locked_sha(project_root)
    temp_dir = Path(tempfile.mkdtemp(prefix=TEMP_PREFIX))
    try:
        script = fetch_pull_script(temp_dir, sha)
        command = ["uv", "run", "--quiet", "--script", str(script), "--install"]
        return subprocess.run(command, cwd=project_root).returncode
    finally:
        shutil.rmtree(temp_dir, onerror=_clear_readonly)


def main() -> int:
    try:
        return install()
    except Stop as stop:
        message = str(stop)
    except OSError as error:
        message = f"安裝中止：{error}"
    sys.stderr.write(f"[install-framework] {one_line(message)}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())

"""專案宣告檔是否進版控的判定.

SessionStart 的 gitignore 檢查以 import 載入；project-init onboard 以檔案路徑載入
受檢專案的本檔，故只匯入標準函式庫。
"""

import subprocess
from pathlib import Path

_CLAUDE_DIR = ".claude"
_GIT_TIMEOUT_SECONDS = 10
STATUS_IGNORED = "被忽略"
STATUS_UNTRACKED = "未追蹤"

# 宣告檔（相對 .claude/） -> 沒進版控時失效的功能
DECLARATIONS = {
    "project-integration/merge-gate.yaml": "合併閘門讀不到宣告，`worktree merge` 會擋下",
    "project-integration/hook-registry.yaml": "新 clone 與其他機器沒有專案自己的 hook",
    "project-integration/framework-update-adaptation/last-adapted.md":
        "framework-update-adaptation 讀不到上次對齊到哪一版",
    "sync-base.json": "其他機器拉取時沒有基準點",
    "sync-preserve.yaml": "其他機器拉取時會覆寫或刪除本地特化檔",
    "sync-skills.yaml": "其他機器拉取時會帶入本專案排除的 skill",
}


def _git(root: Path, args: list) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"git {args[0]} 無法執行：{exc}") from exc


def _git_error(command: str, proc: subprocess.CompletedProcess) -> RuntimeError:
    return RuntimeError(f"git {command} 失敗（結束碼 {proc.returncode}）：{proc.stderr.strip()}")


def unversioned_declarations(project_root: Path) -> list:
    """回傳磁碟上存在但沒進版控的宣告檔：[(路徑, 狀態, 後果)]；git 失敗拋 RuntimeError.

    已暫存未提交者在 ls-files 中，視為已追蹤。
    """
    root = Path(project_root)
    present = {
        f"{_CLAUDE_DIR}/{name}": consequence
        for name, consequence in DECLARATIONS.items()
        if (root / _CLAUDE_DIR / name).is_file()
    }
    if not present:
        return []
    listed = _git(root, ["ls-files", "-z", "--", *present])
    if listed.returncode != 0:
        raise _git_error("ls-files", listed)
    tracked = set(listed.stdout.split("\0"))
    found = []
    for path, consequence in present.items():
        if path in tracked:
            continue
        ignored = _git(root, ["check-ignore", "-q", "--", path])
        if ignored.returncode not in (0, 1):
            raise _git_error("check-ignore", ignored)
        status = STATUS_IGNORED if ignored.returncode == 0 else STATUS_UNTRACKED
        found.append((path, status, consequence))
    return found


def format_notice(found: list) -> str:
    """SessionStart 與 onboard 共用的提示文字；found 為空回空字串."""
    if not found:
        return ""
    lines = [f"[gitignore-check] {len(found)} 個專案宣告檔沒有進版控，只在這台機器有效："]
    lines.extend(f"  {path}（{status}）：{consequence}" for path, status, consequence in found)
    lines.append(
        "  處置：移除忽略它們的 .gitignore 規則後 git add；整個 .claude/ 都忽略時，"
        "改為只忽略框架檔（README〈框架檔不進版控〉）。"
    )
    return "\n".join(lines)

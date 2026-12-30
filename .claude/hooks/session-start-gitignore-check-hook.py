#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["pyyaml"]
# ///

"""
Session Start Gitignore Check Hook

SessionStart 事件觸發時，檢查專案 .gitignore 是否涵蓋 .claude/ runtime state
必要 entry，並用 git ls-files 偵測已被 tracked 但應 ignore 的檔案。

設計動機（PC-019 死循環）：
- commit 後 AUQ 觸發 hook 寫入 runtime state（pm-status.json/dispatch-active.json/
  hook-state/logs/），檔案若被 git tracked → 阻擋 worktree fork（dirty tree）。
- 治本方法：.gitignore 補齊 + `git rm --cached`。
- 本 hook 預先警示避免跨專案/新環境重蹈。

設計要點：
- 非阻擋（不 exit 2），WARN 等級
- 等效 broader pattern 接受（如 `logs/` 等效於 `.claude/logs/`）
- 失敗降級為靜默（不阻塞 session 啟動）

"""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import List, Dict, Any, Optional, Set, Tuple

# 加入 hook_utils 路徑
sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))
from lib import (  # noqa: E402
    setup_hook_logging,
    run_hook_safely,
    read_json_from_stdin,
    get_project_root,
    get_code_root,
)

# 加入 lib 路徑以 import sync 排除 SOT manifest
from lib.sync_exclude_manifest import (  # noqa: E402
    NESTED_LOCAL_ONLY_NAMES,
    is_nested_name_covered,
    required_gitignore_entries,
    retired_gitignore_lines,
)
# 票庫 lock 必要項推導與 project-init onboard 共用（resolve_ticket_root_dir 須留在本模組命名空間，
# 測試以 patch.object(hook, "resolve_ticket_root_dir") 替換）
from lib.ticket_lock_gitignore import (  # noqa: E402
    resolve_ticket_root_dir,
    ticket_lock_required_entry,
)

from lib.project_declarations import (  # noqa: E402
    format_notice,
    unversioned_declarations,
)

from lib.framework_untrack import HEADER_PREFIX  # noqa: E402

EXIT_SUCCESS = 0

_FRAMEWORK_IGNORE = ".claude/.gitignore"
INSTALL_FLAG = "--install"
_GIT_LOCATION_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")

# 必要條目由 lib 的 required_gitignore_entries() 產生（manifest 的 GITIGNORE_EXPECTED
# 加上非 sync 範疇的 GITIGNORE_EXTRA_ENTRIES）。project-init onboard 讀同一個函式，
# 兩邊不各留副本（TASK_AVOIDANCE_FIX_MODE 曾只進本 hook 未進 manifest，即副本漂移的實例）。
# `.claude/<名稱>` 不加目錄尾斜線：check_missing_entries 以正規化裸名比對，
# `.claude/state` 與 `.claude/state/` 等價。巢狀名稱的判定在 lib 的 is_nested_name_covered。
REQUIRED_GITIGNORE_ENTRIES = required_gitignore_entries()

# 偵測「應 ignore 但已被 git tracked」的純 runtime state（前綴/精確匹配 git ls-files）。
#
# [刻意不 derive 自 GITIGNORE_EXPECTED] REQUIRED 問的是「.gitignore 有沒有寫」，本清單
# 問的是「已被 track 會不會出事」，後者只限 runtime state：被 track 會讓工作區持續 dirty、
# 阻擋 worktree fork（PC-019）。settings.local.json、.sync-state.json 等 local-only 設定
# 檔雖在 GITIGNORE_EXPECTED，被 track 不致如此，故不列入。
# 不同步但可 track 的 plans、analyses、migration-backups、.version-release.yaml 屬 manifest
# 類型 E，已不在 GITIGNORE_EXPECTED，也不在本清單。本清單刻意手動維護。
TRACKED_DETECTION_PATTERNS = [
    ".claude/pm-status.json",
    ".claude/dispatch-active.json",
    ".claude/dispatch-active.lock",
    ".claude/ARCHITECTURE_REVIEW_REQUIRED",
    ".claude/TASK_AVOIDANCE_FIX_MODE",
    ".claude/PM_INTERVENTION_REQUIRED",
    ".claude/hook-state/",
    ".claude/state/",
    ".claude/logs/",
]


def parse_gitignore(gitignore_path: Path, logger) -> Set[str]:
    """讀取 .gitignore，回傳非空非註解行的 set（保留原樣，不展開 pattern）。"""
    if not gitignore_path.exists() or not gitignore_path.is_file():
        return set()
    try:
        text = gitignore_path.read_text(encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        logger.warning("讀取 .gitignore 失敗: %s", e)
        return set()

    entries: Set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entries.add(line)
    return entries


def _normalize_ignore_token(token: str) -> str:
    """正規化 gitignore 行 / required entry 為可比對裸名。

    去前導 `.claude/` 或 `/`、去 `**/` 前綴、去尾隨 `/`，使
    `.claude/state/`、`state/`、`**/state/`、`.claude/state` 視為等價，
    自動涵蓋舊 EQUIVALENT_PATTERNS 的 logs/ hook-logs/ 寬鬆比對。
    """
    t = token.strip()
    if t.startswith(".claude/"):
        t = t[len(".claude/"):]
    elif t.startswith("/"):
        t = t[1:]
    if t.startswith("**/"):
        t = t[len("**/"):]
    return t.rstrip("/")


def check_missing_entries(gitignore_entries: Set[str], logger) -> List[str]:
    """對 REQUIRED 逐項檢查；正規化後仍未覆蓋 → 加入缺失清單。

    比對採正規化裸名（_normalize_ignore_token），故 .gitignore 用
    `.claude/state/`、`state/`、`**/state/` 任一形式皆視為覆蓋；
    額外保留 `*.lock` 萬用字元等效（normalize 無法收斂 glob）。
    """
    normalized = {_normalize_ignore_token(e) for e in gitignore_entries}
    has_lock_wildcard = "*.lock" in gitignore_entries
    missing: List[str] = []
    for required in sorted(REQUIRED_GITIGNORE_ENTRIES):
        norm = _normalize_ignore_token(required)
        if norm in NESTED_LOCAL_ONLY_NAMES:
            # 巢狀名稱不可用正規化裸名比對（`.claude/<名稱>` 會被誤判為涵蓋），判定在 lib
            if is_nested_name_covered(norm, gitignore_entries):
                continue
            missing.append(required)
            continue
        if norm in normalized:
            continue
        if norm.endswith(".lock") and has_lock_wildcard:
            continue
        missing.append(required)
    logger.info("gitignore-check: missing %d entry(ies)", len(missing))
    return missing


# 無目錄前綴、可涵蓋任意位置票庫 *.md.lock 的全域寫法（前導 `/` 可選）。
# 不用 _normalize_ignore_token：它為 .claude 內項目設計，會把 `.claude/**/*.lock`
# 剝成 `*.lock` 而誤判為全域涵蓋。
_LOCK_GLOBAL_PATTERNS = frozenset({"*.lock", "*.md.lock", "**/*.lock", "**/*.md.lock"})
_LOCK_SUFFIXES = ("/**/*.md.lock", "/**/*.lock")


def check_ticket_lock_entry(gitignore_entries: Set[str], project_root: Path, logger) -> List[str]:
    """票庫 file_lock sentinel（{ticket}.md.lock）的 gitignore 涵蓋檢查。

    必要項 = `{票庫}/**/*.md.lock`，票庫路徑由 resolve_ticket_root_dir 推導。
    票庫在 `.claude/` 下時既有 `.claude/**/*.lock` 已涵蓋，不另提示。
    回傳缺失清單（0 或 1 項）。
    """
    root_dir = resolve_ticket_root_dir(project_root, logger)
    required = ticket_lock_required_entry(root_dir)
    covered = False
    for raw in gitignore_entries:
        e = raw[1:] if raw.startswith("/") else raw
        if e in _LOCK_GLOBAL_PATTERNS:
            covered = True
            break
        # 帶目錄前綴：僅 `<P>/**/*.lock|*.md.lock` 且 P 為票庫根目錄或其祖先才算涵蓋
        for suffix in _LOCK_SUFFIXES:
            if e.endswith(suffix):
                prefix = e[: -len(suffix)]
                if prefix and (root_dir == prefix or root_dir.startswith(prefix + "/")):
                    covered = True
                    break
        if covered:
            break
    logger.info(
        "gitignore-check: 票庫 lock 必要項 %s -> %s", required, "已涵蓋" if covered else "缺失"
    )
    return [] if covered else [required]


def check_tracked_runtime_state(project_root: Path, logger) -> List[str]:
    """用 git ls-files 偵測應 ignore 但已 tracked 的檔案。"""
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=str(project_root),
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
        logger.warning("git ls-files 執行失敗（降級為空清單）: %s", e)
        return []
    if result.returncode != 0:
        logger.warning("git ls-files 非零退出: %s", result.stderr.strip())
        return []

    tracked: List[str] = []
    # -z：以 NUL 分隔原始路徑，不受 quotepath 加引號/跳脫影響
    for path in result.stdout.split("\0"):
        if not path:
            continue
        for pattern in TRACKED_DETECTION_PATTERNS:
            # 目錄 pattern（結尾斜線）→ prefix 匹配
            if pattern.endswith("/"):
                if path.startswith(pattern):
                    tracked.append(path)
                    break
            else:
                if path == pattern:
                    tracked.append(path)
                    break
    tracked.sort()
    logger.info("gitignore-check: tracked-but-should-ignore %d file(s)", len(tracked))
    return tracked


def build_warning_section(
    missing: List[str],
    tracked: List[str],
    gitignore_exists: bool,
    retired: Optional[List[str]] = None,
) -> str:
    """組裝 markdown 警告區塊。retired 為可移除的舊條目原始行。"""
    lines: List[str] = [
        "## Gitignore 必要 entry 檢查（gitignore-check）",
        "",
    ]
    if not gitignore_exists:
        lines.extend(
            [
                "- [WARNING] gitignore-check: 專案根目錄未偵測到 `.gitignore`，"
                "所有 `.claude/` runtime state 將被 git tracked",
                "  建議建立 `.gitignore` 並加入下列必要 entry。",
                "",
            ]
        )

    if missing:
        lines.append("缺失必要 entry（建議追加到 `.gitignore`）：")
        lines.append("")
        for entry in missing:
            lines.append(f"- [WARNING] gitignore-check: 缺少 `{entry}`")
        lines.append("")
        lines.append("修復建議（追加到 `.gitignore` 末尾）：")
        lines.append("")
        lines.append("```")
        for entry in missing:
            lines.append(entry)
        lines.append("```")
        lines.append("")

    if tracked:
        lines.append("偵測到已被 git tracked 但應 ignore 的 runtime state 檔案：")
        lines.append("")
        for path in tracked:
            lines.append(f"- [WARNING] gitignore-check: `{path}` 已被 git tracked")
        lines.append("")
        lines.append("修復建議（從 git index 移除但保留本地檔案）：")
        lines.append("")
        lines.append("```")
        for path in tracked:
            lines.append(f"git rm --cached {path}")
        lines.append("```")
        lines.append("")

    if retired:
        lines.append("可移除的 `.gitignore` 條目（這些宣告檔已改為進版控，忽略它們會讓新 clone 讀不到）：")
        lines.append("")
        for line in retired:
            lines.append(f"- [INFO] gitignore-check: `{line}` 可移除，移除後把宣告檔 git add")
        lines.append("")

    lines.append(
        "背景：PC-019 死循環——commit 後 AUQ 觸發 hook 寫入 runtime state，"
        "若被 git tracked 會造成 dirty tree 阻擋 worktree fork。"
    )
    return "\n".join(lines)


def build_hook_output(
    missing: List[str],
    tracked: List[str],
    gitignore_exists: bool,
    retired: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """組裝 SessionStart hook JSON 輸出。

    受眾：模型與使用者。完整區塊走 additionalContext 給模型；systemMessage 給使用者，
    列出缺項與已追蹤的檔案（additionalContext 使用者看不到，只寫在那裡等於使用者
    照 onboard 補完 .gitignore 後仍不知道還缺什麼）。
    """
    if gitignore_exists and not missing and not tracked and not retired:
        return {"suppressOutput": True}
    section = build_warning_section(missing, tracked, gitignore_exists, retired)
    return {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": section + "\n",
        },
        "systemMessage": build_user_message(missing, tracked, gitignore_exists, retired),
        "suppressOutput": False,
    }


def build_user_message(
    missing: List[str],
    tracked: List[str],
    gitignore_exists: bool,
    retired: Optional[List[str]] = None,
) -> str:
    """組裝給使用者看的摘要：缺哪些 .gitignore 條目、哪些檔案已被追蹤、哪些舊條目可移除。"""
    lines: List[str] = []
    if not gitignore_exists:
        lines.append("[gitignore-check] 專案根目錄沒有 .gitignore。")
    if missing:
        lines.append(f"[gitignore-check] .gitignore 缺 {len(missing)} 條必要規則，請追加：")
        lines.extend(f"  {entry}" for entry in missing)
    if tracked:
        lines.append(f"[gitignore-check] {len(tracked)} 個本機狀態檔已被 git 追蹤，請 git rm --cached：")
        lines.extend(f"  {path}" for path in tracked)
    if retired:
        lines.append(
            f"[gitignore-check] .gitignore 有 {len(retired)} 條舊規則可移除（宣告檔已改為進版控）："
        )
        lines.extend(f"  {line}" for line in retired)
    return "\n".join(lines)


def check_retired_entries(project_root: Path, logger) -> List[str]:
    """回傳 .gitignore 中可移除的舊條目原始行；沒有 .gitignore 或讀取失敗回空清單。"""
    gitignore_path = project_root / ".gitignore"
    if not gitignore_path.is_file():
        return []
    try:
        text = gitignore_path.read_text(encoding="utf-8")
    except OSError as e:
        logger.warning("讀取 .gitignore 失敗（略過可移除條目檢查）: %s", e)
        return []
    retired = retired_gitignore_lines(text.splitlines())
    logger.info("gitignore-check: retired %d entry(ies)", len(retired))
    return retired


def run_checks(
    project_root: Path, logger, code_root: Optional[Path] = None
) -> Tuple[List[str], List[str], bool]:
    """執行檢查並回傳 (missing, tracked, gitignore_exists)。

    project_root：被檢查的 checkout（.gitignore、git ls-files）。
    code_root：載入中的 .claude 所在根（ticket constants，CR）；None 時同 project_root。
    """
    code_root = code_root or project_root
    gitignore_path = project_root / ".gitignore"
    gitignore_exists = gitignore_path.exists() and gitignore_path.is_file()
    entries = parse_gitignore(gitignore_path, logger) if gitignore_exists else set()
    missing = (
        check_missing_entries(entries, logger)
        if gitignore_exists
        else sorted(REQUIRED_GITIGNORE_ENTRIES)
    )
    if gitignore_exists:
        missing = missing + check_ticket_lock_entry(entries, code_root, logger)
    else:
        missing = missing + [ticket_lock_required_entry(resolve_ticket_root_dir(code_root, logger))]
    tracked = check_tracked_runtime_state(project_root, logger)
    return missing, tracked, gitignore_exists


def check_declaration_notice(project_root: Path, logger) -> str:
    """沒進版控的專案宣告檔提示；git 失敗時放行並回傳原因。"""
    try:
        found = unversioned_declarations(project_root)
    except RuntimeError as e:
        logger.warning("gitignore-check: 宣告檔版控檢查失敗（放行）: %s", e)
        return f"[gitignore-check] 無法檢查專案宣告檔是否進版控：{e}"
    logger.info("gitignore-check: unversioned %d declaration(s)", len(found))
    return format_notice(found)


def _git_read(
    project_root: Path, args: List[str], stdin: Optional[bytes] = None,
    ok_codes: Tuple[int, ...] = (0,),
) -> List[bytes]:
    """唯讀 git 查詢，回傳 NUL 分隔欄位；失敗拋 RuntimeError。

    去掉繼承的 GIT_DIR 等變數，否則查到的是別的 repo 或 index。
    """
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_ENV}
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", *args], cwd=str(project_root), env=env,
            input=stdin, capture_output=True, timeout=10,
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        raise RuntimeError(f"git {args[0]} 無法執行：{e}") from e
    if result.returncode not in ok_codes:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {args[0]} 結束碼 {result.returncode}：{detail}")
    return result.stdout.split(b"\0")[:-1]


def _split_ignored_tracked(project_root: Path) -> Tuple[List[str], List[str]]:
    """已忽略仍追蹤的 .claude/ 檔，分成（忽略清單命中的框架檔, 其他規則命中的檔）。

    以命中來源區分，與遷移守衛（lib.framework_untrack）的放行判定一致：
    專案自己的忽略規則蓋到的自建檔，不可建議停止追蹤。
    """
    paths = _git_read(
        project_root, ["ls-files", "-z", "-ci", "--exclude-standard", "--", ".claude"]
    )
    if not paths:
        return [], []
    fields = _git_read(
        project_root,
        ["check-ignore", "--no-index", "-v", "-n", "-z", "--stdin"],
        stdin=b"".join(path + b"\0" for path in paths),
        ok_codes=(0, 1),
    )
    # 每個路徑四欄：來源、行號、樣式、路徑
    framework: List[str] = []
    others: List[str] = []
    for source, path in zip(fields[::4], fields[3::4]):
        target = framework if source == _FRAMEWORK_IGNORE.encode() else others
        target.append(path.decode("utf-8", errors="replace"))
    return framework, others


def _tracked_note(project_root: Path, logger) -> str:
    try:
        framework, others = _split_ignored_tracked(project_root)
    except RuntimeError as e:
        logger.warning("gitignore-check: 已忽略仍追蹤檢查失敗（放行）: %s", e)
        return f"[gitignore-check] 無法檢查框架檔是否仍被追蹤：{e}"
    logger.info("gitignore-check: ignored-but-tracked %d framework file(s)", len(framework))
    if not framework:
        return ""
    excludes = "".join(f" {shlex.quote(f':(exclude){path}')}" for path in others)
    command = (
        "git ls-files -z -ci --exclude-per-directory=.gitignore -- .claude"
        f"{excludes} | git rm --cached -q --pathspec-from-file=- --pathspec-file-nul"
    )
    return (
        f"[gitignore-check] {len(framework)} 個已忽略的框架檔仍被 git 追蹤"
        f"（例：{'、'.join(framework[:3])}）。在主 checkout 的 main 執行 {command}，"
        f"再 git add {_FRAMEWORK_IGNORE}，確認 git diff --cached --name-only "
        "只列出這些檔與忽略清單後提交。"
    )


def _version_note(project_root: Path, header_line: str, logger) -> str:
    """忽略清單標頭的版本（專案使用）與磁碟 VERSION（本機）不同時的提示。"""
    expected, separator, _ = header_line[len(HEADER_PREFIX):].partition("（")
    try:
        if not separator or not expected.strip():
            raise ValueError(f"{_FRAMEWORK_IGNORE} 首行解析不出版本")
        installed = (project_root / ".claude" / "VERSION").read_text(encoding="utf-8").strip()
    except (OSError, ValueError) as e:
        logger.warning("gitignore-check: 框架版本比對失敗（放行）: %s", e)
        return f"[gitignore-check] 無法比對框架版本：{e}"
    logger.info(
        "gitignore-check: framework version disk=%s project=%s", installed, expected.strip()
    )
    if installed == expected.strip():
        return ""
    return (
        f"[gitignore-check] 這台機器的框架是 {installed}，專案使用 {expected.strip()}。"
        "關閉 session 後在專案根執行 uv run .claude/scripts/sync-claude-pull.py --install，"
        "再重新啟動。"
    )


def framework_lock_notes(project_root: Path, logger) -> List[str]:
    """框架不進版控的專案的兩項不連網檢查；只提示，不寫任何檔。

    .claude/.gitignore 首行不是工具標頭（沒有遷移過）時完全不檢查。
    """
    ignore_file = project_root / _FRAMEWORK_IGNORE
    if not ignore_file.exists():
        return []
    try:
        content = ignore_file.read_bytes()
    except OSError as e:
        logger.warning("gitignore-check: 讀取 %s 失敗（放行）: %s", _FRAMEWORK_IGNORE, e)
        return [f"[gitignore-check] 無法比對框架版本：讀不到 {_FRAMEWORK_IGNORE}（{e}）"]
    if not content.startswith(HEADER_PREFIX.encode("utf-8")):
        return []
    header_line = content.split(b"\n", 1)[0].decode("utf-8", errors="replace")
    tracked = _tracked_note(project_root, logger)
    version = _version_note(project_root, header_line, logger)
    # 框架檔仍被追蹤時 --install 會中止，故追蹤提示排在前面
    if tracked and INSTALL_FLAG in version:
        version += "框架檔仍被追蹤時 --install 會中止，先處理上一則。"
    return [note for note in (tracked, version) if note]


def append_notice(output: Dict[str, Any], notice: str) -> Dict[str, Any]:
    """把提示接到 additionalContext（模型）與 systemMessage（使用者）；notice 為空原樣回傳。"""
    if not notice:
        return output
    specific = output.get("hookSpecificOutput", {})
    message = output.get("systemMessage")
    return {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": specific.get("additionalContext", "") + notice + "\n",
        },
        "systemMessage": f"{message}\n{notice}" if message else notice,
        "suppressOutput": False,
    }


def main() -> int:
    """主入口：讀 stdin（可忽略）→ 執行檢查 → 輸出 JSON。"""
    logger = setup_hook_logging("session-start-gitignore-check-hook")
    logger.info("gitignore-check hook 啟動")

    try:
        read_json_from_stdin(logger)
    except Exception as e:  # noqa: BLE001
        logger.warning("讀取 stdin 失敗（忽略）: %s", e)

    try:
        project_root = get_project_root()
    except Exception as e:  # noqa: BLE001
        logger.error("取得 project_root 失敗，降級為靜默: %s", e)
        print(json.dumps({"suppressOutput": True}, ensure_ascii=False))
        return EXIT_SUCCESS

    missing, tracked, gitignore_exists = run_checks(
        project_root, logger, code_root=get_code_root()
    )
    retired = check_retired_entries(project_root, logger)
    output = build_hook_output(missing, tracked, gitignore_exists, retired)
    output = append_notice(output, check_declaration_notice(project_root, logger))
    for note in framework_lock_notes(project_root, logger):
        output = append_notice(output, note)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    logger.info(
        "gitignore-check hook 完成（missing=%d, tracked=%d, retired=%d, gitignore_exists=%s）",
        len(missing),
        len(tracked),
        len(retired),
        gitignore_exists,
    )
    return EXIT_SUCCESS


if __name__ == "__main__":
    sys.exit(run_hook_safely(main, "session-start-gitignore-check"))

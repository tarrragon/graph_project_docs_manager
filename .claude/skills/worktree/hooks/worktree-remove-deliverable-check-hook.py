#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""
Worktree Remove Deliverable-On-Main Check Hook - PreToolUse (Bash)

Guard A（來源：未提交產品碼遭 force-remove 遺失事故）：偵測 `git worktree remove`，在移除前檢查
該 worktree 分支是否仍有未 merge 進 main 的 commit（即未落地的交付物）。

事故重現：parsley 在 worktree 建檔+測試通過但只 ticket CLI auto-commit metadata，
未 git commit 產品碼；PM merge 僅得 metadata，再 `worktree remove --force` 致產品碼
永久遺失（git fsck 無 unreachable）。

本 hook 防護：remove 前若 `git log main..<branch>` 有觸及檔案的未合併 commit →
阻擋（exit 2），要求 PM 先 merge/cherry-pick 或顯式確認。
`--force` 不繞過本檢查（檢查在 CC runtime hook 層，先於 git 執行）。

Guard C（來源 issue 46 症狀四；由 Guard B 改名，避免
與 worktree-pre-dispatch-branch-drift-hook 的 Guard B 撞號，見 worktree-operations.md
第 32 行代號分配說明）：merge 完成後 Guard A 即放行，但 worktree working tree 內
未提交的修改（已追蹤或未追蹤）無人把關，`remove --force` 會使其永久遺失。本
hook 在 remove 前額外檢查 target worktree 的 `git status --porcelain`，非空即
阻擋並列出將遺失的內容（依未追蹤/已追蹤分組，比照 worktree-merge-reminder-hook）。

Hook 類型：PreToolUse
匹配工具：Bash
退出碼：0 = 放行，2 = 阻擋（stderr 回饋給 Claude）
"""

import os
import re
import shlex
import sys
from pathlib import Path
from typing import Callable, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "hooks"))

from lib.command_target import git_targets
from lib.git_command_parse import contains_git_word, find_git_invocations
from lib import (
    setup_hook_logging,
    run_hook_safely,
    read_json_from_stdin,
    run_git,
    get_worktree_list,
    get_main_checkout_root,
)


STATUS_UNKNOWN_BLOCK_MESSAGE = """[Guard C] 無法查詢 worktree 狀態，禁止 remove

worktree: {path}
分支: {branch}

git status 在該路徑執行失敗，無法確認有沒有未提交的修改。remove（尤其 --force）
會刪除未提交的修改且不可逆，因此查不到狀態時一律阻擋。

處置（擇一）：
  1. 相對路徑可能解析到別處：改用絕對路徑重試 git worktree remove。
  2. 先確認狀態：git -C {path} status
     能正常列出時，依結果處理未提交變更後再 remove。
  3. 目錄確實已不存在：不需要 remove，改用 git worktree prune 清掉登記。"""


UNDECIDED_TARGET_MESSAGE = """[Guard C] 看不出要移除哪個 worktree，禁止 remove

命令中的路徑: {path}

路徑含變數或命令替換，或相對路徑的起點看不出來，無法確認有沒有未提交的修改；
remove 刪掉的未提交內容救不回來。改用字面絕對路徑，並把 remove 單獨放在一條命令。"""

# 僅用於 find_git_invocations 回傳 None（命令無法解析）時的退路；
# 可解析的命令一律走 lib.git_command_parse。
# git 與 worktree 之間只允許全域選項，訊息文字提到 worktree remove 時不算。
_VALUE_OPTION = r"(?:-C|-c|--git-dir|--work-tree|--namespace)"
_REMOVE_PATTERN = re.compile(
    r"\bgit(?:\s+" + _VALUE_OPTION + r"\s+(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s\"']\S*)"
    r"|\s+(?!" + _VALUE_OPTION + r"\s)-\S+)*"
    r"\s+worktree\s+remove\b(?P<rest>[^\n;&|]*)",
)

BLOCK_MESSAGE ="""[Guard A] worktree 分支有未 merge 進 main 的交付物，禁止 remove

worktree: {path}
分支: {branch}
未合併 commit 觸及檔案（{count} 個）：
{files}

事故背景：worktree 建好+測試通過但產品碼未進 main 時 remove，會永久遺失
（git fsck 無 unreachable）。這正是未提交產品碼遭 force-remove 遺失事故的根因。

修復方式（擇一）：
  1. 先 merge（走合併閘門，隔離索引一步完成，不留 MERGE_HEAD 殘局）：
       {merge_cmd}
     若被擋下，依 stderr 訊息修正後重試（合併本身已對 branch-verify
     豁免，仍被擋通常是其他內容 guard，如 reference-stability-rule8）
  2. 或 cherry-pick 有價值 commit 後再 remove
  3. 用世界平面固定值驗證交付物已在 main（tool-output-trust 規則 3）：
       git show main:<where.files> | head    # 有內容才代表已落地
       git ls-tree -r main --name-only | grep <file>

確認交付物確在 main 後，再執行 remove。

內容已由不同寫法取代（分支 commit 刻意不合入，例如重派後捨棄的舊版本）：
  不要為讓守衛放行而造無內容的合併。改用顯式、可稽核的丟棄：
    git -C {path} checkout --detach          # 分支不再被 worktree 檢出
    git branch -D {branch}                   # 輸出含 tip hash，記入 ticket 以便 reflog 還原
    git worktree remove {path}               # 無對應分支，Guard A 略過
  丟棄前先核對取代關係：git diff main {branch} -- <上列檔案>

詳見：.claude/pm-rules/worktree-operations.md（階段 3：清理後 / Guard A）"""


_MAX_LISTED_FILES = 5
_MAX_DISCARD_PATHS = 20
_SNAPSHOT_PREFIX = "merge-gate-"  # 合併閘門快照的目錄名開頭（gate_common.SNAPSHOT_PREFIX）
_DELETED_STATUS = frozenset({" D", "D "})


def _listed(files: List[str], full_command: str) -> List[str]:
    """列出前幾個檔名，其餘只寫數量與查看全部的命令。"""
    lines = ["  - {}".format(f) for f in files[:_MAX_LISTED_FILES]]
    if len(files) > _MAX_LISTED_FILES:
        lines.append("  - 其餘 {} 個省略，查看全部：{}".format(len(files) - _MAX_LISTED_FILES, full_command))
    return lines


def _discard_commands(path: str, untracked: List[str], tracked: List[str]) -> List[str]:
    """捨棄列出的變更。以最上層路徑指定範圍：`restore .` 與不帶 `--` 的 clean 會被清空工作區守衛擋下。"""
    def tops(files: List[str]) -> str:
        names = [part.strip('"') for f in files for part in f.split(" -> ")]
        found = sorted({shlex.quote(n.split("/", 1)[0]) for n in names})
        return " ".join(found) if len(found) <= _MAX_DISCARD_PATHS else "<要捨棄的路徑>"

    where = shlex.quote(path)
    commands = []
    if tracked:
        commands.append("git -C {} restore --staged --worktree -- {}".format(where, tops(tracked)))
    if untracked:
        commands.append("git -C {} clean -fd -- {}".format(where, tops(untracked)))
    return commands


def _split_dirty_lines(dirty_lines: List[str]) -> Tuple[List[str], List[str]]:
    """依 porcelain 狀態碼分組：未追蹤（``??``）vs 已追蹤但未提交（其餘）。

    比照 worktree-merge-reminder-hook.py 的 ``get_dirty_files`` 分組邏輯
    ，讓 Guard C 阻擋訊息呈現與清理提醒訊息一致，避免同一
    worktree 在兩個 hook 的訊息中出現不同分類。
    """
    untracked = [line[3:] for line in dirty_lines if line[:2] == "??"]
    tracked_modified = [line[3:] for line in dirty_lines if line[:2] != "??"]
    return untracked, tracked_modified


def _merge_command(branch: Optional[str], logger) -> str:
    """落地 main 的建議指令（`/worktree merge`）。

    lazy import worktree_manager：本 hook 是阻擋型守衛，不為建議字串在載入期
    引入約 2000 行模組的 import 失敗點；失敗時退回通用字面並記 warning。
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        from worktree_manager import merge_suggestion_command
        if branch:
            return merge_suggestion_command(branch)
    except Exception as exc:  # 建議字串不得使守衛失效；已記日誌後退回
        logger.warning("無法載入 worktree_manager，建議退回通用字面：%s", exc)
    target = shlex.quote(branch) if branch else "<branch>"
    return "/worktree merge --branch {}".format(target)


def _format_dirty_block_message(
    path: str, branch: Optional[str], dirty_lines: List[str], logger
) -> str:
    """組出 Guard C（未提交變更）阻擋訊息。

    三項修正：(a) 依未追蹤/已追蹤分組列出檔案，比照
    worktree-merge-reminder-hook 的清理提醒呈現；(b) restore 與 clean 拆為
    可逐字執行的獨立命令並標明作用對象，commit 選項補上後續的 merge 步驟（否則 commit 後分支仍未合併，
    Guard A 會接著擋下 remove）；(c) `git status --porcelain` 為唯讀命令，
    移出「修復方式擇一」改列為獨立的「驗證」步驟——原本混列會讓選它的人
    誤以為已處理，實際仍會被擋。
    """
    untracked, tracked_modified = _split_dirty_lines(dirty_lines)
    status_command = "git -C {} status --porcelain".format(shlex.quote(path))

    lines: List[str] = [
        "[Guard C] worktree 有未提交的變更，禁止 remove",
        "",
        "worktree: {}".format(path),
    ]
    if untracked:
        lines.append("未追蹤（{} 項，remove --force 會靜默丟棄）：".format(len(untracked)))
        lines.extend(_listed(untracked, status_command))
    if tracked_modified:
        lines.append("已追蹤但未提交（{} 項，remove --force 會遺失修改內容）：".format(len(tracked_modified)))
        lines.extend(_listed(tracked_modified, status_command))
        if all(ln[:2] in _DELETED_STATUS for ln in dirty_lines if ln[:2] != "??"):
            lines.append("  已追蹤的變更全部是刪除，沒有修改內容。")
    if os.path.basename(path.rstrip("/")).startswith(_SNAPSHOT_PREFIX):
        lines.append("這是合併閘門的快照：行程結束後，下一次 /worktree merge 會自動清掉，不需手動移除。")

    lines.extend([
        "",
        "背景：merge 完成後 Guard A 即放行，但 working tree 內未提交的修改（已追蹤或",
        "未追蹤）不在 commit 歷史中，`remove --force` 會使其永久遺失。這是",
        "未提交產品碼遺失事故在「merge 已完成」路徑下的變體（issue 46 症狀四）。",
        "",
        "修復方式（擇一，完成後執行下方「驗證」步驟確認）：",
        "  1. 保留變更並落地 main：",
        "       git -C {} add <exact-path>".format(path),
        "       git -C {} diff --cached --name-only   # 確認只含目標檔".format(path),
        '       git -C {} commit -m "<message>"'.format(path),
    ])
    lines.append("       {}".format(_merge_command(branch, logger)))
    if not branch:
        lines.append("       # <branch> 為此 worktree 對應分支")
    lines.extend([
        "  2. 確認列出的變更都可捨棄（如暫存/測試殘留）後清除，不可復原：",
        *("       " + command for command in _discard_commands(path, untracked, tracked_modified)),
        "",
        "驗證（處理後執行，確認 working tree 已 clean 才可 remove）：",
        "  git -C {} status --porcelain   # 無輸出即代表 clean".format(path),
        "",
        "詳見：.claude/pm-rules/worktree-operations.md（階段 3：清理後 / Guard C）",
    ])
    return "\n".join(lines)


def _extract_remove_paths(command: str, logger) -> List[str]:
    """只取路徑部分的 `_extract_remove_targets`（保留既有呼叫端與測試的介面）。"""
    return [path for path, _ in _extract_remove_targets(command, logger)]


def _extract_remove_targets(
    command: str, logger, base_dir: Optional[str] = None
) -> List[Tuple[str, Optional[str]]]:
    """從 Bash 命令抽取所有 `git worktree remove` 的（目標路徑, repo 基準）。

    呼叫由 lib.git_command_parse 找出；路徑或目錄含變數時，以 lib.command_target 證明得出的
    值代入。仍含變數或命令替換、或相對路徑的起點判不出時，路徑帶 `$`，由 `_is_undecided` 擋下。

    Args:
        command: 完整 Bash 命令字串
        logger: hook logger，供記錄解析結果（可觀測性規則 4）
        base_dir: 命令開始執行的目錄（payload 的 cwd）；None 取 hook 行程 cwd

    Returns:
        (目標 worktree 路徑, repo 基準) 清單。repo 基準為命令執行的目錄；判不出而路徑為絕對
        路徑時為該路徑，由 worktree 自己查所屬 repo；None 表示以 hook 行程 cwd 為準。
    """
    targets: List[Tuple[str, Optional[str]]] = []
    if not contains_git_word(command):
        return targets
    invocations = find_git_invocations(command, {"worktree"})
    if invocations is None:
        targets = [(p, None) for p in _regex_fallback_paths(command)]
        logger.warning(
            "無法解析命令（長度 %d），退回正則擷取 %d 個路徑", len(command), len(targets)
        )
        return targets
    start = os.path.realpath(base_dir or os.getcwd())
    removals = [inv for inv in invocations if inv.args[:1] == ["remove"]]
    for inv, (path, directory) in zip(removals, _proven_removals(command, start, len(removals))):
        path = path or _first_operand(inv.args[1:])
        if path is not None:
            targets.append(_locate(path, directory, inv, start))
    logger.debug("解析到 %d 個 remove 目標：%s", len(targets), targets)
    return targets


def _first_operand(args: List[Optional[str]]) -> Optional[str]:
    """濾掉 flag（--force / -f 等）後的第一個引數；看不出值（None）的引數也算。"""
    return next((a for a in args if a is None or not a.startswith("-")), None)


def _proven_removals(command: str, base_dir: str, count: int) -> List[Tuple[Optional[str], Optional[str]]]:
    """依序為每個移除操作證明得出的（路徑, 命令執行的目錄），證明不出的欄位為 None。

    證明到的個數與原本偵測到的不同時，代表兩邊看法不同，全部不採用。
    """
    calls = [t for t in git_targets(command, {"worktree"}, base_dir) or [] if t.words[1:2] == ["remove"]]
    if len(calls) != count:
        return [(None, None)] * count
    return [(_first_operand(t.words[2:]), t.directory) for t in calls]


# 相對路徑的起點判不出時加在路徑前，與含變數的路徑走同一個判定
_UNDECIDED_PREFIX = "$(起點不明)/"


def _locate(path: str, directory: Optional[str], inv, start: str) -> Tuple[str, Optional[str]]:
    """移除目標的實際路徑與 repo 基準；directory 為證明得出的目錄。"""
    if directory == start and not inv.dash_c_paths:
        return path, None
    if directory is None and inv.dash_c_paths and not inv.dir_unknown:
        directory = inv.effective_dir or None
    # 前面的字面 cd 換到別處而沒有證明時，不能以 hook 的 cwd 起算：會檢查到別的 repo 或同名 worktree
    moved = bool(inv.effective_dir) and os.path.realpath(inv.effective_dir) != start
    unsure = inv.dir_unknown or moved
    if os.path.isabs(path):
        return path, directory or (path if unsure else None)
    if directory:
        return os.path.normpath(os.path.join(directory, path)), directory
    return (_UNDECIDED_PREFIX + path if unsure else path), None


def _is_undecided(path: str) -> bool:
    return any(ch in path for ch in "$`*?")


def _regex_fallback_paths(command: str) -> List[str]:
    """命令無法解析時的退路：以正則擷取路徑（如 `echo "..." | sh` 管線接 shell）。"""
    paths: List[str] = []
    for match in _REMOVE_PATTERN.finditer(command):
        tokens = [t for t in match.group("rest").split() if not t.startswith("-")]
        if tokens:
            paths.append(tokens[0].strip("'\""))
    return paths


def _branch_of_worktree(
    worktree_path: str, logger, repo_dir: Optional[str] = None
) -> Optional[str]:
    """查 worktree 路徑對應的分支名。

    改用共用層 lib.git_utils.get_worktree_list，路徑比對鍵
    採正規化後的絕對路徑（Context Bundle 分歧表結論）——原本以 `Path(...).
    name` 末段比對，同名不同層的兩個 worktree（如
    `.claude/worktrees/agent-abc` 與另一 repo 下同名目錄）會誤配；絕對路徑
    比對可正確區分。

    Returns:
        分支名（get_worktree_list 已剝除 refs/heads/ 前綴），或 None
        （detached / 找不到 / git 失敗）
    """
    worktrees = get_worktree_list(cwd=repo_dir)
    if not worktrees:
        return None

    target = os.path.normpath(os.path.abspath(worktree_path))
    for wt in worktrees:
        wt_path = wt.get("path", "")
        if wt_path and os.path.normpath(os.path.abspath(wt_path)) == target:
            return wt.get("branch")
    return None


def _unmerged_files(
    branch: str, logger, repo_dir: Optional[str] = None
) -> Optional[List[str]]:
    """查 `main..<branch>` 未合併 commit 觸及的檔案。

    Returns:
        檔案清單（可能空 = 無未合併產出）；None = git 查詢失敗（不阻擋）
    """
    # 先確認有未合併 commit
    log_out = run_git(
        ["git", "log", "main..{}".format(branch), "--oneline"],
        cwd=repo_dir, timeout=10, logger=logger,
    )
    if log_out is None:
        return None  # git 失敗，不阻擋
    if not log_out.strip():
        return []  # 無未合併 commit

    diff_out = run_git(
        ["git", "diff", "--name-only", "main...{}".format(branch)],
        cwd=repo_dir, timeout=10, logger=logger,
    )
    if diff_out is None:
        return None
    return [f for f in diff_out.splitlines() if f.strip()]


def _all_patches_on_main(branch: str, logger, repo_dir: Optional[str] = None) -> bool:
    """`git cherry main <branch>` 輸出全為 `-`（每個 commit 的 patch 在 main 已有等價者）。

    無輸出或 git 失敗回傳 False（維持 Guard A 既有阻擋判定，不放寬）。
    """
    out = run_git(["git", "cherry", "main", branch], cwd=repo_dir, timeout=10, logger=logger)
    lines = [ln for ln in (out or "").splitlines() if ln.strip()]
    return bool(lines) and all(ln.startswith("-") for ln in lines)


def _dirty_status(worktree_path: str, logger) -> Optional[List[str]]:
    """查 target worktree 的未提交變更清單；查詢失敗回傳 None。

    2026-11-12 收緊：原本經 get_uncommitted_files，共用層把「git 查詢失敗」
    與「無變更」都回傳空清單，Guard C 因此在查詢失敗時放行，而 remove --force
    會刪除未提交的修改且不可逆。改用 run_git 直接取 porcelain，兩者分開回傳。
    路徑不存在（cwd 無效）同樣回傳 None。

    Returns:
        `"XY filename"` 格式的行清單（空 = 無變更），或 None（查詢失敗）
    """
    out = run_git(["git", "status", "--porcelain"], cwd=worktree_path, timeout=10, logger=logger)
    if out is None:
        return None
    return [ln for ln in out.splitlines() if ln.strip()]


def _guard_a(
    path: str, branch: Optional[str], logger, repo_dir: Optional[str] = None
) -> Optional[str]:
    """Guard A：檢查分支是否有未 merge 進 main 的交付物。

    回傳非 None 即為阻擋訊息；回傳 None 表示放行（含分支查找失敗、無對應
    分支、git 查詢失敗、無未合併交付物等各種放行情境，皆已於函式內記錄
    對應日誌）。repo_dir 為 `-C` 指向的 repo（None = hook 行程 cwd）。
    """
    if not branch:
        logger.info("worktree %s 無對應分支（detached/找不到），略過 Guard A", path)
        return None

    files = _unmerged_files(branch, logger, repo_dir)
    if files is None:
        logger.warning("分支 %s 未合併檢查失敗（git 錯誤），放行 Guard A", branch)
        return None
    if not files:
        logger.info("分支 %s 無未合併交付物，Guard A 放行", branch)
        return None

    if _all_patches_on_main(branch, logger, repo_dir):
        logger.info("分支 %s 內容已在 main（patch 等價，git cherry 全為 -），Guard A 放行", branch)
        return None

    files_list = "\n".join(_listed(
        sorted(files), "git -C {} diff --name-only main...{}".format(shlex.quote(path), shlex.quote(branch))))
    logger.warning("阻擋 remove：分支 %s 有 %d 個未合併交付物檔案", branch, len(files))
    return BLOCK_MESSAGE.format(
        path=path, branch=branch, count=len(files), files=files_list,
        merge_cmd=_merge_command(branch, logger),
    )


def _guard_c(
    path: str, branch: Optional[str], logger, repo_dir: Optional[str] = None
) -> Optional[str]:
    """Guard C（由 Guard B 改名避免撞號）：檢查
    target working tree 本身是否有未提交變更。不依賴 Guard A 的分支查找是否
    成功——即使找不到分支，working tree 仍可能有需要保留的未提交內容。
    repo_dir 僅為與 Guard A 統一簽章，Guard C 以 path 本身為查詢目錄。
    """
    dirty_lines = _dirty_status(path, logger)
    if dirty_lines is None:
        logger.warning("阻擋 remove：worktree %s 狀態查詢失敗，無法確認有無未提交變更", path)
        return STATUS_UNKNOWN_BLOCK_MESSAGE.format(path=path, branch=branch or "(未知)")
    if not dirty_lines:
        logger.info("worktree %s 無未提交變更，Guard C 放行", path)
        return None

    logger.warning("阻擋 remove：worktree %s 有 %d 項未提交變更", path, len(dirty_lines))
    return _format_dirty_block_message(path, branch, dirty_lines, logger)


LOSS_SCAN_TIMEOUT_SECONDS = 15  # 分派清單給本 hook 30 秒，前兩道檢查另需時間

LOSS_BLOCK_MESSAGE = """[Guard D] 移除會一併刪除無法還原的檔，禁止 remove

worktree: {path}
{detail}

git 不會提示這些檔，刪除後無法還原。

處置（擇一）：
  1. 要留的檔先移到 worktree 以外，再重試。
  2. 確定不要：{command}"""

LOSS_UNKNOWN_MESSAGE = """[Guard D] 讀不到 worktree 內被忽略的檔，禁止 remove

worktree: {path}
原因: {reason}

無法確認會不會刪掉 .env 這類無法還原的檔。排除原因後重試。"""


def _guard_d(
    path: str, branch: Optional[str], logger, repo_dir: Optional[str] = None
) -> Optional[str]:
    """Guard D：被忽略且無法還原的檔、改過的框架檔。只有 scratch/ 自用檔時放行；匯入失敗、讀不到、逾時都阻擋。"""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        from ignored_loss import removal_findings
        worktree = os.path.abspath(path)
        main_root = get_main_checkout_root(Path(worktree))
        findings = removal_findings(worktree, str(main_root or worktree), timeout=LOSS_SCAN_TIMEOUT_SECONDS)
    except Exception as exc:
        logger.error("Guard D 無法判定，阻擋 remove：%s", exc, exc_info=True)
        return LOSS_UNKNOWN_MESSAGE.format(path=path, reason="{}: {}".format(type(exc).__name__, exc))
    if not findings.blockers:
        logger.info("worktree %s 無不可還原的被忽略檔，Guard D 放行（scratch/ %d 個）", path, len(findings.disposable))
        return None
    lost = [name for item in findings.blockers for name in item.files]
    summary = "、".join("{} {}".format(len(item.files), item.label) for item in findings.blockers)
    logger.warning("阻擋 remove：worktree %s 有 %d 個無法還原的被忽略檔（%s）", path, len(lost), summary)
    command = ("worktree cleanup --branch {} --discard-ignored".format(shlex.quote(branch)) if branch
               else "此 worktree 沒有分支，刪掉上列檔案後重試")
    ignored_command = "git -C {} status --porcelain --ignored".format(shlex.quote(path))
    detail = "\n".join(
        "{} {}：\n{}".format(len(item.files), item.label, "\n".join(_listed(item.files, ignored_command)))
        for item in findings.blockers)
    return LOSS_BLOCK_MESSAGE.format(path=path, detail=detail, command=command)


# 表驅動 Guard 清單：新增 Guard 只需在此 tuple 加一個元素，不需在 main() 加分支。
# 每個 guard 簽章一致：(path, branch, logger, repo_dir) -> Optional[str]（阻擋訊息或 None）。
GUARDS: Tuple[Callable[..., Optional[str]], ...] = (
    _guard_a,
    _guard_c,
    _guard_d,
)


def _log_empty_targets(command: str, logger) -> None:
    """未取得任何 remove 目標時，依 find_git_invocations 結果分三種情況記日誌。"""
    invocations = find_git_invocations(command, {"worktree"})
    if invocations is None:
        logger.warning("命令無法解析且正則退路未命中任何 remove 路徑，放行")
        return
    if any(inv.args and inv.args[0] == "remove" for inv in invocations):
        logger.info("worktree remove 命令但無法靜態解析路徑（批量腳本？），放行")
        return
    logger.debug("非 remove 命令（字面含 worktree 與 remove 但無 git worktree remove 呼叫），放行")


def main() -> int:
    """Hook 主邏輯。"""
    logger = setup_hook_logging("worktree-remove-deliverable-check")

    input_data = read_json_from_stdin(logger)
    if not input_data:
        return 0

    tool_input = input_data.get("tool_input") or {}
    command = tool_input.get("command", "")
    if not command or "worktree" not in command or "remove" not in command:
        logger.debug("非 worktree remove 命令，放行")
        return 0

    targets = _extract_remove_targets(command, logger, input_data.get("cwd"))
    if not targets:
        _log_empty_targets(command, logger)
        return 0

    for path, repo_dir in targets:
        if _is_undecided(path):
            logger.warning("decision=deny reason=undecided_target path=%s", path)
            print(UNDECIDED_TARGET_MESSAGE.format(path=path), file=sys.stderr)
            return 2
        branch = _branch_of_worktree(path, logger, repo_dir)
        for guard in GUARDS:
            message = guard(path, branch, logger, repo_dir)
            if message:
                print(message, file=sys.stderr)
                return 2

    return 0


if __name__ == "__main__":
    sys.exit(run_hook_safely(main, "worktree-remove-deliverable-check", fail_closed=True))

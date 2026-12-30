#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6.0"]
# ///
"""
.claude 資料夾同步腳本 - 從獨立 repo 拉取更新

跨平台支援：macOS / Linux / Windows
依賴：Python 3.8+, git

拉取內容:
  - .claude/ 目錄所有檔案（同步覆蓋 + 清理遠端已刪除的檔案）
  - FLUTTER.md（若遠端 project-templates 中存在）

不覆蓋內容:
  - 根目錄 CLAUDE.md（保留專案特定配置）
  - .claude/hook-logs/（本地日誌）
  - .claude/handoff/（本地交接檔案）

Safety net:
  上游 repo 的 hook 檔案 mode 可能已損壞（Windows 推送時 NTFS 無 exec bit），
  本腳本會在同步後自動對 .claude/hooks/**/*.py 強制 chmod +x。
  完整背景與除錯指南詳見 WINDOWS-NOTES.md。
"""

import argparse
import filecmp
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

try:
    import yaml
except ImportError:
    yaml = None

# 排除分類與 should_exclude 由 SSOT manifest 統一提供（ARCH-020）。
# pull 端的三方合併用 should_exclude 過濾 LOCAL_ONLY / 憑證檔，避免本地 runtime
# state 被遠端 delta 蓋掉，與 push/status 端共用同一判定避免漂移。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.sync_exclude_manifest import (  # noqa: E402,F401
    ALL_TOOL_ARTIFACT_PATTERNS,
    LOCAL_ONLY_PATTERNS,
    PER_PROJECT_PATTERNS,
    PER_PROJECT_ROOT_FILES,
    TOOL_ARTIFACT_DIR_SUFFIXES,
    is_preserved as _is_preserved,  # preserve 判定與 push 共用（目錄項以前綴比對）
    preserve_touches_dir as _preserve_touches_dir,
    should_exclude_on_pull as should_exclude,  # pull 方向多排除 .github/（發佈通道資產）
    should_exclude_skill,
    _is_skill_path,
    load_sync_skills_config,
)
# 衝突標記殘留掃描與 REMOTE_ONLY 由可重用模組提供（tarrragon/claude#88），
# 與 SessionStart hook 共用同一範圍判準。
from lib.sync_conflict_residue import (  # noqa: E402,F401
    REMOTE_ONLY,
    SYNC_CONFLICTS_DIR,
    detect_conflict_residue,
    is_outside_pull_scope,
    link_target,
    scan_conflict_marker_residue,
)
from lib.skill_version_diff import (  # noqa: E402,F401
    LOC_CHANGELOG,
    LOC_DUNDER,
    LOC_PLUGIN,
    LOC_PYPROJECT,
    SKILL_DRIFT_PREVIEW_LIMIT,
    check_skill_versions,
    extract_frontmatter_metadata_version,
    extract_skill_versions,
    format_skill_version_diff,
    replace_frontmatter_metadata_version,
    report_skill_repo_drift,
)
from lib.executable_bits import (  # noqa: E402,F401
    iter_shebang_files,
    restore_shebang_exec_bits,  # 保留匯入：test_sync_exec_bit_shebang 以此斷言 pull/push 共用判定
)
# base 與 pin 存在入版控的 sync-base.json，與 push/status 共用同一讀寫入口
from lib.sync_base_store import (  # noqa: E402,F401
    BASE_ACQUIRED_HEAD_FIELD,
    BASE_SHA_FIELD,
    PINNED_VERSION_FIELD,
    read_sync_base_field,
    write_sync_base_field,
)
from lib.git_command_parse import is_literal_pathspec_token  # noqa: E402
from lib.hook_registry import COMMAND_TEMPLATE, merge_dispatch_registry  # noqa: E402,F401
from lib.project_hook_registry import manifest_commands, sync as project_hook_registry_sync  # noqa: E402,F401
# 拆分自本檔的六個 sync_pull_* 模組；本檔頂層 re-import 所有搬走的名稱，
# 供 main 協調層與以本檔為命名空間的測試取用。
# base 與 pin 存在入版控的 sync-base.json（讀寫入口見 lib/sync_base_store.py，
# 與 push/status 共用），其狀態操作在 sync_pull_state。
from lib.sync_pull_preserve import (  # noqa: E402,F401
    PreserveParseError,
    load_preserve_list,
)
from lib.sync_pull_merge import (  # noqa: E402,F401
    BaseBlobReadError,
    FROZEN_PC_DUPLICATES,
    GIT_CLONE_TIMEOUT_SECONDS,
    GIT_HTTP_LOW_SPEED_LIMIT_BYTES,
    GIT_HTTP_LOW_SPEED_TIME_SECONDS,
    OVERRIDE_MARKER,
    PRESERVE_DELTA_LABELS,
    PendingBaseBlobReadError,
    REPO_URL,
    VERSION_FILES_TAKE_UPSTREAM,
    _CHANGELOG_VERSION_RE,
    _CLONE_CORRUPTION_MARKERS,
    _OVERRIDE_SKIPPED,
    _PC_FILENAME_RE,
    _PROVENANCE_UPSTREAM_RE,
    _SKILL_MD_FILENAME,
    _re,
    _address_path,
    _align_skill_version_addresses,
    _apply_case_rename_pair,
    _apply_renumbered_pc,
    _atomic_remove,
    _atomic_write,
    _build_provenance_note,
    _detect_case_only_renames,
    _disable_auto_gc,
    _ensure_conflicts_dir,
    _find_case_variant_dirent,
    _git_merge_three_files,
    _is_clone_corruption,
    _is_crlf_checkout,
    _is_overridden_skill,
    _local_ever_had_path,
    _merge_normalized,
    _next_available_pc_number,
    _read_upstream_blob,
    _rel_under_claude,
    _renumber_pc_content,
    _report_preserve_skipped,
    _resolve_skill_metadata_version_conflict,
    _rewrite_version_address,
    _rollback,
    _semver_key,
    apply_upstream_delta,
    build_local_pc_index,
    clone_repo,
    compute_upstream_delta,
    find_project_root,
    parse_pc_filename,
    print_color,
    resolve_pc_collision,
    run_git,
    three_way_merge_file,
)
from lib.sync_pull_state import (  # noqa: E402,F401
    PENDING_BASE_SHA_FIELD,
    PENDING_DELTA_FILES_FIELD,
    PIN_LATEST,
    SYNC_STATE_FILENAME,
    _BUMP_NOT_SET,
    _load_sync_state,
    _pending_round_delta_files,
    _save_sync_state,
    git_private_path,
    is_base_reachable,
    read_base_sha,
    read_pending_base_sha,
    read_pinned_version,
    read_pulled_untracked,
    resolve_done,
    resolve_target_ref,
    update_pinned_version,
    warn_pending_base,
    write_base_sha,
    write_pending_base_sha,
    write_pulled_untracked,
)
from lib.sync_pull_overlay import (  # noqa: E402,F401
    BACKUP_IGNORE_PATTERNS,
    EMPTY_DIR_SUFFIX,
    LinkedTargetError,
    MAX_CHANGED_FILES_DISPLAY,
    MIN_BOUND_SHA_LENGTH,
    SKIP_DURING_SYNC,
    SyncAborted,
    _LARGE_FILE_THRESHOLD,
    _claude_root_of,
    _confirm_full_overlay,
    _differs_only_by_crlf,
    _files_differ,
    _git_tracked_644_paths,
    _is_git_tracked,
    _is_intentionally_deleted,
    _make_should_exclude_ignore,
    _report_override_skipped,
    _reset_override_skipped,
    _sha_matches,
    _should_skip_sync_item,
    _write_overlay_list_file,
    OVERLAY_LIST_FILE_NAME,
    backup_claude_dir,
    cleanup_stale_files,
    collect_remote_files,
    detect_changed_packages,
    find_linked_targets,
    format_linked_targets,
    preview_overlay_changes,
    reconcile_declared_deletions,
    restore_executable_bits,
    should_use_full_overlay,
    sync_directory,
)
from lib.framework_gitignore import (  # noqa: E402
    drop_skill,
    framework_entries,
    has_block,
    has_header,
    ignore_lines,
    kept_files,
    lists_skill,
    worktreeinclude_text,
)
from lib.sync_pull_install import (  # noqa: E402
    disk_files,
    ignored_project_files,
    skill_project_files,
    tracked_files,
    unpulled_skill_files,
    upstream_file_list,
    FrameworkWriteFailed,
    InstallRefused,
    apply_framework_version,
    framework_untracked,
    framework_write_paths,
    install_command,
    list_local_changes,
    locked_target,
    mixed_tracking,
    plan_path_swaps,
    resolve_installed_commit,
    stop_mixed_tracking,
)
from lib.sync_pull_hooks import (  # noqa: E402,F401
    AUTO_REGISTERED_FIELD,
    HOOK_IMPORT_INCOMPLETE_MARKER,
    HOOK_IMPORT_TEST_RELPATH,
    HOOK_IMPORT_TEST_TIMEOUT_SECONDS,
    _HOOK_CMD_SCRIPT_RE,
    _UNVERIFIED_CHECKS,
    _collect_registered_hook_script_paths,
    _insert_hook_into_settings,
    _load_auto_registered,
    _reclaim_auto_registered,
    _save_auto_registered,
    _script_of,
    _warn_auto_register_skipped,
    _warn_missing_optional_dependency,
    _warn_unrecorded_dispatch_duplicates,
    auto_register_hooks,
    collect_upstream_registrations,
    report_unregistered_upstream_hooks,
    rebuild_local_hooks_from_registry,
    verify_hook_imports,
    verify_local_settings_no_hooks,
)
from lib.sync_pull_audit import (  # noqa: E402,F401
    FrameworkIncomplete,
    find_unexplained_missing,
    _classify_orphans_by_case,
    _classify_reverse_orphans_by_case,
    _list_base_files,
    _print_file_list,
    _print_orphan_audit,
    _print_orphan_fallback,
    _print_orphan_split,
    _print_reverse_orphans,
    _settings_registered_scripts,
    classify_orphans_by_base,
    compute_orphan_candidates,
    compute_reverse_orphan_candidates,
    detect_pending_case_renames,
    detect_upstream_renames,
    run_audit,
    warn_conflict_residue,
    warn_upstream_deleted_residue,
)

# skill-sync 是零框架依賴的獨立 uv 套件，未安裝為本腳本的 import 路徑；以 sys.path
# 取用其 public API（與 sync-claude-push.py 對稱）。report_skill_repo_drift 內部
# 延遲 import skill_sync.cli，須在呼叫前確保此路徑已在 sys.path（ARCH-BAL-016：
# pull 端若各自重寫取檔與 repo 來源會與 push 端比對不同的遠端）。
sys.path.insert(
    0, str(Path(__file__).resolve().parent.parent / "skills" / "skill-sync")
)

# 全量 overlay 等待確認而中止（SyncAborted.NON_INTERACTIVE）的專屬結束碼。
# 避開 0（成功）、1（其他中止與使用者回答 N）、2（argparse 參數錯誤）；
# /sync-pull 判斷表依此碼進入確認步驟，--confirm-overlay 後續相關檢查可沿用。
EXIT_CONFIRM_REQUIRED = 10
_UPSTREAM_STATUS_LINES: list[str] = []


def check_uncommitted_changes(project_root: Path) -> None:
    """檢查 .claude 的未提交變更。

    執行 git diff 檢查工作目錄和暫存區是否有未提交的變更。
    若發現變更則輸出警告訊息並終止程式，防止同步時發生衝突。

    參數:
        project_root: 專案根目錄路徑

    異常:
        呼叫 sys.exit(1)，若有未提交變更或 git 命令失敗則終止程式
    """
    result = run_git(
        ["diff", "--name-only", "--", ".claude"],
        cwd=str(project_root),
    )
    cached = run_git(
        ["diff", "--cached", "--name-only", "--", ".claude"],
        cwd=str(project_root),
    )
    if result.returncode != 0 or cached.returncode != 0:
        print_color("警告: git diff 執行失敗，請確認 git 狀態正常", "red")
        sys.exit(1)
    has_changes = bool(result.stdout.strip() or cached.stdout.strip())
    if has_changes:
        print_color("警告: .claude 有未提交的變更", "red")
        print("請先提交或暫存變更，避免衝突")
        sys.exit(1)


# 上游腳本較新時的重新執行。上游 repo root 對應本地 .claude/，
# 故上游腳本相對路徑為 scripts/sync-claude-pull.py。
UPSTREAM_SCRIPT_REL = "scripts/sync-claude-pull.py"
SCRIPT_RERUN_GUARD_ENV = "SYNC_CLAUDE_PULL_RERUN_GUARD"


class ScriptUpgradeRerun(Exception):
    """上游腳本較本地新：本輪合併改由上游腳本重新執行，main 據此接手。

    temp_dir 由 _clone_and_backup 補上（建立者才知道），main 在 finally 清理。
    """

    def __init__(self, upstream_sha: str, backup_dir: Path) -> None:
        super().__init__("上游 sync-claude-pull.py 較新，改由上游版本重新執行")
        self.upstream_sha = upstream_sha
        self.backup_dir = backup_dir
        self.temp_dir: Path | None = None


def _local_script_path() -> Path:
    """本地正在執行的腳本路徑（獨立函式供測試替換）。"""
    return Path(__file__).resolve()


def _decide_script_upgrade(
    temp_dir: Path,
    base_sha: str | None,
    base_reachable: bool,
    preserve: set[str],
    claude_dir: Path,
) -> tuple[bool, str | None]:
    """判定本輪是否改由上游腳本執行。傳回 (是否重新執行, 不重新執行時的說明)。

    不重新執行且無說明 = 無需處理（守衛已設、上游無腳本、兩者位元組相同）。
    """
    if os.environ.get(SCRIPT_RERUN_GUARD_ENV):
        return False, None
    upstream_script = temp_dir / UPSTREAM_SCRIPT_REL
    if not upstream_script.is_file():
        return False, None
    try:
        local_bytes = _local_script_path().read_bytes()
        upstream_bytes = upstream_script.read_bytes()
    except OSError as exc:
        sys.stderr.write(f"[sync-pull] 無法比對腳本版本，沿用本地腳本: {exc}\n")
        return False, None
    # autocrlf 檢出（#166）：與三方合併相同，比對前本地 CRLF 轉 LF（base 另行檢查）
    if _is_crlf_checkout(local_bytes, None, upstream_bytes):
        local_bytes = local_bytes.replace(b"\r\n", b"\n")
    if local_bytes == upstream_bytes:
        return False, None
    if UPSTREAM_SCRIPT_REL in preserve:
        return False, "本地腳本列在 sync-preserve（preserve），沿用本地腳本執行本輪合併"
    if base_reachable and base_sha:
        base_bytes = _read_upstream_blob(temp_dir, base_sha, UPSTREAM_SCRIPT_REL)
        if base_bytes is not None and local_bytes != base_bytes:
            return False, "本地腳本與上次同步版本不同（本地特化），沿用本地腳本執行本輪合併"
    return _upstream_version_is_newer(temp_dir, claude_dir)


_STRICT_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")


def _read_version_tuple(version_file: Path) -> tuple[int, int, int] | None:
    """嚴格解析 VERSION 檔的 major.minor.patch；讀不到或解析不了回 None。"""
    try:
        text = version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    match = _STRICT_SEMVER_RE.match(text)
    if not match:
        return None
    return tuple(int(g) for g in match.groups())  # type: ignore[return-value]


def _upstream_version_is_newer(
    temp_dir: Path, claude_dir: Path
) -> tuple[bool, str | None]:
    """只有上游 VERSION 數值高於本地 VERSION 時才允許重新執行。"""
    upstream_v = _read_version_tuple(temp_dir / "VERSION")
    local_v = _read_version_tuple(claude_dir / "VERSION")
    if upstream_v is None or local_v is None:
        return False, "VERSION 讀不到或無法解析（上游或本地），沿用本地腳本執行本輪合併"
    if upstream_v > local_v:
        return True, None
    up_txt = ".".join(map(str, upstream_v))
    local_txt = ".".join(map(str, local_v))
    return False, (
        f"上游版本 {up_txt} 不高於本地版本 {local_txt}，沿用本地腳本執行本輪合併"
    )


def _rerun_with_upstream_script(exc: ScriptUpgradeRerun, project_root: Path) -> int:
    """以上游腳本重新執行本輪 pull，傳回子程序結束碼；finally 清理 temp_dir 與備份。"""
    temp_dir = exc.temp_dir
    try:
        print_color(
            f"上游 sync-claude-pull.py 已更新（上游 {exc.upstream_sha[:12]}），"
            "改由上游版本執行本輪合併",
            "green",
        )
        env = os.environ.copy()
        env[SCRIPT_RERUN_GUARD_ENV] = "1"
        result = subprocess.run(
            [sys.executable, str(temp_dir / UPSTREAM_SCRIPT_REL), *sys.argv[1:]],
            cwd=str(project_root),
            env=env,
        )
        return result.returncode
    except OSError as err:
        sys.stderr.write(f"[sync-pull] 無法啟動上游腳本: {err}\n")
        return 1
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        shutil.rmtree(exc.backup_dir, ignore_errors=True)


class BackupFailed(Exception):
    """建立備份失敗（磁碟空間不足等）；main 據此印原因與處置後以 1 結束。

    temp_root 是備份所在的系統暫存目錄，cause 是原始例外。
    """

    def __init__(self, temp_root: Path, cause: OSError) -> None:
        super().__init__(str(cause))
        self.temp_root = temp_root
        self.cause = cause


def _discard_backup(backup_dir: Path) -> None:
    """刪除備份內容，保留 backup_dir 內的 dry-run 清單檔。"""
    shutil.rmtree(backup_dir / ".claude", ignore_errors=True)
    (backup_dir / "FLUTTER.md").unlink(missing_ok=True)


def _sync_with_backup(
    project_root: Path,
    temp_dir: Path,
    confirm_overlay: bool | str = False,
    bump_target: object = _BUMP_NOT_SET,
    install: bool = False,
) -> Path:
    """執行備份和同步操作。

    備份當前配置，然後同步遠端更新至本地。
    返回備份目錄路徑。

    參數:
        project_root: 專案根目錄
        temp_dir: 臨時目錄（含遠端 repo 內容）
        confirm_overlay: 全量 overlay 是否已由呼叫端明示確認（--confirm-overlay）
        bump_target: --bump 目標（_BUMP_NOT_SET = 未帶 --bump；None = latest；
            字串 = 指定版）。tag 解析成功後才寫入 pin，失敗時狀態檔不變。
        install: --install，裝入 sync-base.json 鎖定版本，不寫基準點

    傳回:
        backup_dir: 備份目錄路徑
    """
    claude_dir = project_root / ".claude"

    # 備份當前配置
    print_color("備份當前配置...")
    backup_dir = Path(tempfile.mkdtemp(prefix="claude-backup-"))
    flutter_md = project_root / "FLUTTER.md"
    try:
        backup_claude_dir(claude_dir, backup_dir / ".claude")
        if flutter_md.exists():
            shutil.copy2(flutter_md, backup_dir / "FLUTTER.md")
    except OSError as err:  # 含 shutil.Error
        shutil.rmtree(backup_dir, ignore_errors=True)
        raise BackupFailed(backup_dir.parent, err) from err

    # 載入本地特化檔案清單
    preserve = load_preserve_list(claude_dir)
    if preserve:
        print_color(f"   載入 {len(preserve)} 個 sync-preserve 路徑", "green")
        for rel_path in sorted(preserve):
            full_path = claude_dir / rel_path
            if not full_path.exists():
                print_color(f"   警告: preserve 清單中的檔案不存在: {rel_path}", "yellow")

    # 載入 sync-skills.yaml 選擇性同步設定
    skills_config = load_sync_skills_config(claude_dir)
    if skills_config["mode"] != "all" or skills_config["private"]:
        print_color(  # i18n-exempt
            f"   sync-skills: mode={skills_config['mode']}"
            + (f", include={skills_config['include']}" if skills_config["mode"] == "select" else "")
            + (f", private={skills_config['private']}" if skills_config["private"] else ""),
            "green",
        )

    # pin-aware：解析目標 commit（pin 特定版 = tag commit；latest/未設 = HEAD）。
    # pin 特定版時 checkout 該 commit，使後續流程（diff/show/rev-parse HEAD）皆對齊
    # pinned target 而非上游最新 HEAD，收斂壞變更爆炸半徑。latest/未設時 target ==
    # HEAD，不 checkout，行為與現行完全一致（向後相容硬約束）。
    bumping = bump_target is not _BUMP_NOT_SET
    pinned_version = bump_target if bumping else read_pinned_version(claude_dir)
    try:
        target_sha = (
            locked_target(temp_dir, claude_dir) if install
            else resolve_target_ref(temp_dir, pinned_version)
        )
        head_sha = run_git(["rev-parse", "HEAD"], cwd=str(temp_dir)).stdout.strip()
        if target_sha != head_sha:
            label = "安裝鎖定版本" if install else f"版本 pin：{pinned_version}"
            print_color(
                f"   {label} → 對齊上游 {target_sha[:12]}（非最新 HEAD）",
                "green",
            )
            checkout = run_git(["checkout", "--detach", target_sha], cwd=str(temp_dir))
            if checkout.returncode != 0:
                print_color(
                    f"   無法 checkout pin 目標 {target_sha[:12]}: {checkout.stderr.strip()}",
                    "red",
                )
                sys.exit(1)

        # 框架未納入版控：以磁碟 VERSION 對應的 commit 為合併基準
        untracked = framework_untracked(
            project_root, collect_remote_files(temp_dir), preserve
        )
        mixed = mixed_tracking(
            project_root, collect_remote_files(temp_dir), preserve
        )
        if install and not untracked and not mixed:
            raise InstallRefused(InstallRefused.TRACKED)
        base_sha = read_base_sha(claude_dir)
        installed_sha = (
            resolve_installed_commit(temp_dir, claude_dir, base_sha)
            if untracked else None
        )
    except InstallRefused:
        shutil.rmtree(backup_dir, ignore_errors=True)
        raise
    if mixed:  # 任何寫入之前停下；完整清單留在備份目錄
        _discard_backup(backup_dir)
        raise stop_mixed_tracking(project_root, backup_dir, mixed, MISSING_PREVIEW_LIMIT)

    # 快照同步前 skill 版本（pull 尾端輸出 skill 版本 diff 摘要）
    skill_versions_before = extract_skill_versions(claude_dir / "skills")

    # 決定同步策略：三方合併（有可達 base）或全量 overlay（向後相容 fallback）
    merge_base = installed_sha if untracked else base_sha
    base_reachable = (
        is_base_reachable(temp_dir, merge_base) if merge_base else False
    )
    use_full_overlay = not untracked and should_use_full_overlay(claude_dir, base_reachable)
    _reset_override_skipped()

    # 要寫或刪的路徑上有本地連結時，在任何寫入之前停下
    if untracked:
        touched = framework_write_paths(project_root, temp_dir, installed_sha)
    elif use_full_overlay:
        touched = collect_remote_files(temp_dir)
    else:
        touched = compute_upstream_delta(temp_dir, merge_base)
    links = find_linked_targets(claude_dir, touched, preserve, skills_config)
    if links:
        raise LinkedTargetError(links, backup_dir)
    if untracked:  # 檔案目錄互換被本地內容擋住時，同樣在任何寫入之前停下
        try:
            plan_path_swaps(
                project_root, temp_dir, installed_sha, preserve, skills_config
            )
        except InstallRefused:
            _discard_backup(backup_dir)
            raise

    # 上游腳本較新時改由上游腳本執行本輪（在任何寫入 .claude/ 之前，
    # 含 --bump 的 pin：交棒後的上游腳本會把先寫入的 pin 判為未提交變更而中止）
    rerun, script_note = _decide_script_upgrade(
        temp_dir, merge_base, base_reachable, preserve, claude_dir
    )
    if script_note:
        sys.stderr.write(f"[sync-pull] {script_note}\n")
    if rerun:
        raise ScriptUpgradeRerun(target_sha, backup_dir)

    # 確定由本腳本執行本輪後才寫入 pin（交棒時由上游腳本自行寫入）
    if bumping:
        update_pinned_version(claude_dir, pinned_version)
        print_color(
            f"已更新 pinned_version 為 {pinned_version or PIN_LATEST}",  # i18n-exempt
            "green",
        )

    # base SHA 是否可推進的判定旗標。full overlay 路徑無三方合併衝突
    # 概念（其 preserved_conflicts 是本地獨有檔轉存，非上游內容遺失），維持
    # 空清單即代表「無阻擋理由」；三方合併路徑於下方賦予實際衝突清單。
    conflicts: list[str] = []
    # 只在框架未納入版控時填：沒有標記的衝突、前次留下而仍在磁碟的標記
    markerless: dict[str, str] = {}
    leftover: list[str] = []

    if use_full_overlay:
        # H4 fallback：無 base SHA 或 base 不可達 → 全量 overlay（舊版行為）
        if base_sha and not base_reachable:
            print_color(
                f"   警告: base SHA {base_sha[:12]} 在上游不可達（force-push/GC？），"
                "降級為全量 overlay", "yellow"
            )
        print_color("更新 .claude 資料夾（全量 overlay）...")
        print_color(f"   [dry-run] 上游 target SHA: {target_sha}", "yellow")  # i18n-exempt
        remote_files = collect_remote_files(temp_dir)

        # full overlay 前 dry-run 預覽（讓覆蓋/刪除/跳過復活在發生前可見）
        will_overwrite, will_delete, will_skip_resurrection = preview_overlay_changes(
            temp_dir, claude_dir, remote_files, preserve, project_root
        )
        if will_overwrite:
            print_color(f"   [dry-run] 將覆蓋 {len(will_overwrite)} 個本地檔案", "yellow")
            for w in will_overwrite[:50]:
                print_color(f"     ~ {w}")
        if will_delete:
            tracked_extra = [r for r, t in will_delete if t]
            untracked_extra = [r for r, t in will_delete if not t]
            print_color(
                f"   [dry-run] {len(will_delete)} 個本地獨有檔："
                f"{len(tracked_extra)} 個 git 追蹤將轉 {SYNC_CONFLICTS_DIR}/、"
                f"{len(untracked_extra)} 個非追蹤將刪除", "yellow"
            )
            for r in tracked_extra[:50]:
                print_color(f"     -> conflict: {r}")
            for r in untracked_extra[:50]:
                print_color(f"     - delete: {r}")
        if will_skip_resurrection:
            print_color(
                f"   [dry-run] 將跳過復活 {len(will_skip_resurrection)} 個本地刻意刪除檔"
                "（git 史最後事件為刪除）:", "yellow"
            )
            for r in will_skip_resurrection[:50]:
                print_color(f"     x skip-resurrection: {r}")

        if will_overwrite or will_delete or will_skip_resurrection:
            list_file = _write_overlay_list_file(
                backup_dir, target_sha, will_overwrite, will_delete, will_skip_resurrection
            )
            print_color(f"   [dry-run] 完整清單檔: {list_file}", "yellow")  # i18n-exempt

        # overlay 有本地變更時需確認才執行
        if will_overwrite or will_delete:
            _confirm_full_overlay(backup_dir, confirm_overlay, target_sha)

        file_count = sync_directory(temp_dir, claude_dir, preserve, project_root=project_root, skills_config=skills_config)
        print_color(f"   已更新 {file_count} 個檔案", "green")

        # PC-APP-002 防護 (b)：以 dry-run 預覽的「非追蹤真刪」數為宣稱數，孤兒清理
        # 後與實際刪除清單對帳。預覽（刪除前的全量差集預測）與實際（cleanup 後）若
        # 脫節，列出超出宣稱的檔，消除「宣稱遮蔽實際刪除」的盲區。
        declared_delete_count = sum(1 for _rel, is_tracked in will_delete if not is_tracked)

        removed, preserved_conflicts = cleanup_stale_files(
            claude_dir, remote_files, preserve
        )
        if removed:
            # 2026-08：刪除是不可逆動作，過去以 green + 「已清理」措辭呈現，讀來
            # 像例行成功訊息而非需要留意的資料刪除；即使本清單已排除 git 追蹤檔
            # （_is_git_tracked 案例級大小寫 fallback 修復後才成立），仍改用醒目
            # 的 red + 「刪除」措辭，讓刪除類訊號不被排版弱化為版本統計。
            print_color(
                f"   [警示] 刪除 {len(removed)} 個非 git 追蹤的過時檔案"
                "（若非預期請立即檢查）:",
                "red",
            )
            for r in removed:
                print_color(f"     - {r}")
        else:
            print_color("   無過時檔案需清理", "green")

        reconcile_declared_deletions(declared_delete_count, removed)
        if preserved_conflicts:
            print_color(
                f"   {len(preserved_conflicts)} 個本地獨有 git 追蹤檔已轉存 "
                f"{SYNC_CONFLICTS_DIR}/（非刪除）:", "yellow"
            )
            for p in preserved_conflicts:
                print_color(f"     -> {p}")
    else:
        if untracked:
            if installed_sha:
                changed = list_local_changes(
                    project_root, temp_dir, installed_sha, preserve, skills_config
                )
                if changed:
                    print_color(f"   {len(changed)} 個框架檔有本地修改（合併時保留）:")
                    for rel in changed:
                        print_color(f"     * {rel}")
            print_color("更新 .claude 資料夾（框架未納入版控，以磁碟版本為基準）...")
            try:
                applied, conflicts, upstream_deleted_residue, markerless = (
                    apply_framework_version(
                        project_root, temp_dir, target_sha, base_sha,
                        preserve, skills_config,
                    )
                )
            except FrameworkWriteFailed as failed:
                failed.backup_dir = backup_dir
                raise
        else:
            # A3 三方合併：只搬 base→HEAD delta 涉及的檔案，保留本地刪除與 runtime state
            print_color("更新 .claude 資料夾（三方合併）...")
            applied, conflicts, upstream_deleted_residue = apply_upstream_delta(
                project_root, temp_dir, merge_base, preserve, skills_config,
                pending_base_sha=read_pending_base_sha(claude_dir),
            )
        print_color(f"   已套用 {applied} 個 delta 變更", "green")
        if conflicts:
            print_color(
                f"   {len(conflicts)} 個檔案衝突，upstream 非衝突變更已套用至工作區，"
                f"衝突區塊以標記待人工解決（對照副本存 {SYNC_CONFLICTS_DIR}/）:",
                "red",
            )
            for c in conflicts:
                print_color(f"     - {c}")
            # VERSION/CHANGELOG.md 等版本檔不受本次未解衝突阻擋，會照常前進；
            # 明示此落差，不靠讀者自行推論版本號代表全量同步完成
            print_color(
                "   警告: 版本號/CHANGELOG 可能已依 upstream 前進，"
                "但上列檔案仍含未解衝突標記，內容與版本號未必完全一致，"
                "請人工解決衝突後再次確認",
                "yellow",
            )
        if untracked:
            leftover = [
                rel for rel in scan_conflict_marker_residue(claude_dir)
                if rel not in conflicts
            ]
            if markerless:
                print_color(
                    f"   {len(markerless)} 個檔案衝突且檔內沒有標記"
                    "（本地內容保留，上游版本另存）:",
                    "red",
                )
                for rel, saved in markerless.items():
                    print_color(f"     - .claude/{rel}｜上游版本: .claude/{saved}")
                conflicts = conflicts + list(markerless)
            if leftover:
                print_color(
                    f"   {len(leftover)} 個檔案仍有未解衝突標記: {', '.join(leftover)}",
                    "red",
                )
            if conflicts or leftover:
                _UNRESOLVED.extend(conflicts + leftover)
        if not conflicts and not leftover:
            print_color("   無衝突", "green")
        # 缺口 1：上游已刪但本地分歧保留之檔，pull 結尾通報（非阻擋）
        if upstream_deleted_residue:
            warn_upstream_deleted_residue(
                upstream_deleted_residue,
                renames=detect_upstream_renames(temp_dir, merge_base),
                registered_scripts=_settings_registered_scripts(claude_dir),
            )

    _report_override_skipped()

    # 全量反向比對：列出上游有但本地無的遺漏檔案
    reverse_orphans = compute_reverse_orphan_candidates(
        claude_dir, temp_dir, preserve
    )
    _print_reverse_orphans(claude_dir, reverse_orphans)
    missing, version_missing = find_unexplained_missing(
        claude_dir, reverse_orphans, skills_config, use_git_history=not untracked
    )

    # IMP-BAL-002 根本修復第二項：有未解衝突時不推進 base SHA，
    # 對齊 git merge 語意——衝突未解則 HEAD 不動。base 停留舊點使下次 pull
    # 從舊 base 重算 delta：已套用的檔此時本地已等於 upstream，三方合併對它們
    # 為 no-op；未解的衝突會被重新提出，直到人工處理（.sync-conflicts/ 解完後
    # 再次 pull 即可推進）。已知取捨：衝突長期未解，base 永久停留於舊點，每次
    # pull 重算全量 delta 並重複告警（fail-visible，優於原行為的 fail-silent
    # 永久遺失）。
    #
    # 上一段「已套用的檔此時本地已等於 upstream」的前提，在衝突分支寫回
    # 工作區之前並不成立——衝突檔原本整檔 continue、本地檔完全不動，故
    # local != upstream 卻仍被當作 no-op 對待，delta 只會隨每次 pull 累積、
    # 衝突只會更多（單向棘輪）。本次修復（衝突結果寫回工作區，含合併標記）
    # 使前提成立：本地檔已含 upstream 非衝突 hunk，人工解完標記後即與
    # upstream 一致，下次 pull 才真的收斂。
    #
    # base 收斂（tarrragon/claude#88）：衝突輪把本輪上游 HEAD 記為 pending base，
    # 操作者解完衝突後以 --resolve-done 確認無殘留標記再升為 base，不需手改
    # 狀態檔。無衝突輪直接推進 base 並清除舊的 pending。
    head_result = run_git(["rev-parse", "HEAD"], cwd=str(temp_dir))
    upstream_head = head_result.stdout.strip() if head_result.returncode == 0 else ""
    if install:
        pass  # --install 不寫基準點；衝突由收尾的標記掃描以 1 結束
    elif conflicts:
        print_color(  # i18n-exempt
            f"   有 {len(conflicts)} 個未解衝突，暫不推進 base SHA",  # i18n-exempt
            "yellow",
        )
        if upstream_head:
            write_pending_base_sha(
                claude_dir,
                upstream_head,
                _pending_round_delta_files(temp_dir, merge_base, preserve),
            )
            print_color(  # i18n-exempt
                f"   已記錄 pending base: {upstream_head[:12]}；解完衝突後執行"  # i18n-exempt
                " sync-pull --resolve-done 推進 base",  # i18n-exempt
                "yellow",
            )
    elif upstream_head and not missing and not leftover:
        write_base_sha(claude_dir, upstream_head)
        write_pending_base_sha(claude_dir, None)
        print_color(f"   已記錄 base SHA: {upstream_head[:12]}", "green")  # i18n-exempt

    # 還原 hook 檔案的 executable bit（上游 mode 損壞的 safety net）
    restored = restore_executable_bits(claude_dir)
    if restored:
        print_color(f"   已還原 {restored} 個 shebang 檔案的執行權限", "green")

    # 偵測套件版本變更
    print_color("檢查套件版本變更...")  # i18n-exempt
    detect_changed_packages(project_root)

    # Skill 版本 diff 摘要
    skill_versions_after = extract_skill_versions(claude_dir / "skills")
    skill_diff = format_skill_version_diff(skill_versions_before, skill_versions_after)
    if skill_diff:
        # 2026-08：format_skill_version_diff 把「移除」與「新增/更新」放在同一
        # 段 green 文字裡，讀來像例行版本統計而非刪除告警（P0 事故的兩則被弱化
        # 訊號之一）。不改動共用函式（push 端亦消費，語意不同），改在呼叫端用
        # before/after 快照自行判定移除項，於例行摘要前插入獨立的 red 警示行。
        removed_skill_names = sorted(set(skill_versions_before) - set(skill_versions_after))
        if removed_skill_names:
            print_color(
                f"   [警示] {len(removed_skill_names)} 個 skill 入口檔在本次同步後"
                f"消失：{', '.join(removed_skill_names)}"
                "（若非刻意移除，請用 git status 檢查 .claude/skills/ 是否有非預期刪除）",
                "red",
            )
        print_color(skill_diff, "green")

    # Skill 庫內容漂移檢查（與 push 端對稱恢復）。pull 是本地
    # skills 被遠端覆寫的時刻，漂移在 pull 之後產生的機率高於 push 之後，
    # 原本只在 push 端呼叫使收尾區塊失去對稱性。比對邏輯與呈現格式與 push 端
    # 共用同一份 .claude/lib/skill_version_diff.py::report_skill_repo_drift。
    drift_report = report_skill_repo_drift(claude_dir)
    print_color(drift_report, "yellow")

    if missing:
        raise FrameworkIncomplete(missing, version_missing, target_sha, backup_dir, untracked)

    _refresh_framework_ignore(project_root, temp_dir, target_sha, install)

    if untracked and not install:
        _INSTALL_HINT.append(install_command(target_sha))

    return backup_dir


class FlagStopped(Exception):
    """忽略清單相關旗標在改動任何檔之前停下；訊息是停下的原因。"""


_NOT_MAIN_CHECKOUT = (
    "只在主 checkout 的 main 分支執行。在其他分支把框架檔改成追蹤或不追蹤，"
    "切換分支時 git 會刪掉磁碟上的檔。"
)
_ROOT_IGNORES_CLAUDE = (
    "專案根的 .gitignore 忽略了整個 .claude/，git 不會讀 .claude/.gitignore。"
    "先移除那一行再重跑。"
)
_UNPAIRED_MARKERS = ".worktreeinclude 的 claude-framework 標記不成對，請手動修正後重跑。"


def _read_text(path: Path) -> str:
    """保留原換行字元讀入；不存在回空字串，不是 UTF-8 拋 FlagStopped。"""
    if not path.is_file():
        return ""
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            return handle.read()
    except UnicodeDecodeError:
        shown = f".claude/{path.name}" if path.parent.name == ".claude" else path.name
        raise FlagStopped(f"{shown} 不是 UTF-8，請轉成 UTF-8 後重跑。") from None


def _has_tool_header(root: Path) -> bool:
    """.claude/.gitignore 是否帶工具標頭；解不開的檔不是本工具寫的。"""
    try:
        return has_header(_read_text(root / ".claude" / ".gitignore"))
    except FlagStopped:
        return False


def _write_text(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)


class RestoreFailed(Exception):
    """寫檔失敗且原內容寫不回去；不可宣稱未改動。"""


def _file_bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def _restore(originals: dict[Path, bytes | None]) -> None:
    """把內容已變的檔寫回原樣；寫不回去拋 RestoreFailed。"""
    failed = []
    for path, data in originals.items():
        try:
            if _file_bytes(path) == data:
                continue
            if data is None:
                path.unlink()
            else:
                path.write_bytes(data)
        except OSError as exc:
            failed.append(f"{path}（{exc}）")
    if failed:
        raise RestoreFailed("、".join(failed))


def _write_all(files: dict[Path, str]) -> dict[Path, bytes | None]:
    """寫入全部檔案並傳回原內容；任一寫入失敗時還原已寫的檔。"""
    originals = {path: _file_bytes(path) for path in files}
    try:
        for path, text in files.items():
            _write_text(path, text)
    except OSError as exc:
        _restore(originals)
        raise FlagStopped(f"寫檔失敗：{exc}") from exc
    return originals


def _require_main_checkout(root: Path) -> None:
    branch = run_git(["symbolic-ref", "--short", "-q", "HEAD"], cwd=str(root))
    dirs = run_git(
        ["rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"],
        cwd=str(root),
    )
    paths = dirs.stdout.splitlines()
    main_checkout = (
        dirs.returncode == 0 and len(paths) == 2
        and Path(paths[0]).resolve() == Path(paths[1]).resolve()
    )
    if branch.stdout.strip() != "main" or not main_checkout:
        raise FlagStopped(_NOT_MAIN_CHECKOUT)


def _require_claude_not_ignored(root: Path) -> None:
    result = run_git(
        ["check-ignore", "-q", ".claude/project-integration/_probe"], cwd=str(root)
    )
    if result.returncode == 0:
        raise FlagStopped(_ROOT_IGNORES_CLAUDE)
    if result.returncode != 1:
        raise FlagStopped(f"git check-ignore 失敗：{result.stderr.strip()}")


def _installed_version_sha(temp_dir: Path, claude_dir: Path) -> str:
    try:
        sha = resolve_installed_commit(temp_dir, claude_dir, read_base_sha(claude_dir))
    except InstallRefused:
        raise FlagStopped(
            "磁碟上的框架版本（.claude/VERSION）在上游沒有對應的 tag，無法分辨本地修改。"
        ) from None
    if sha is None:
        raise FlagStopped("沒有 .claude/VERSION，不知道已安裝的框架版本。")
    return sha


def _list_local_changes(root: Path, temp_dir: Path) -> None:
    """印「改過的框架檔」與「自建檔」兩段；不改任何檔。"""
    claude_dir = root / ".claude"
    sha = _installed_version_sha(temp_dir, claude_dir)
    changed = list_local_changes(
        root, temp_dir, sha, load_preserve_list(claude_dir),
        load_sync_skills_config(claude_dir), include_tracked=True,
    )
    upstream = {r.casefold() for r in upstream_file_list(temp_dir, sha)}
    tracked = {r.casefold() for r in tracked_files(root)}
    print_color(f"改過的框架檔（{len(changed)} 個）:")
    for rel in changed:
        print_color(f"  .claude/{rel}")
    on_disk = sorted({*disk_files(claude_dir), *skill_project_files(claude_dir)})
    own = [r for r in on_disk if r.casefold() not in upstream]
    print_color(f"自建檔（{len(own)} 個）:")
    for rel in own:
        state = "已追蹤" if rel.casefold() in tracked else "未追蹤"
        print_color(f"  {state}  .claude/{rel}")


class _IgnorePlan(NamedTuple):
    files: dict[Path, str]  # 要寫入的 {路徑: 全文}
    modified: list[str]  # 改過、不屬於 skill、忽略後修改不進版控的框架檔
    kept_skills: list[str]  # 保留追蹤、之後拉取不更新的框架 skill


def _plan_framework_ignore(root: Path, temp_dir: Path, sha: str) -> _IgnorePlan:
    """依已安裝版本與專案現況算出兩個檔的新內容；標記不成對拋 ValueError。"""
    claude_dir = root / ".claude"
    preserve = load_preserve_list(claude_dir)
    skills_config = load_sync_skills_config(claude_dir)
    upstream = upstream_file_list(temp_dir, sha)
    tracked = tracked_files(root)
    version_tracked = "VERSION" in tracked
    changed = list_local_changes(
        root, temp_dir, sha, preserve, skills_config, include_tracked=version_tracked
    )
    if version_tracked:
        known = {r.casefold() for r in upstream}
        own = {r for r in tracked if r.casefold() not in known}
        own |= {r for r in changed if r.startswith("skills/")}
        own |= unpulled_skill_files(root, preserve, skills_config)
    else:
        own = tracked
    entries = framework_entries(upstream, own)
    keep = kept_files(preserve, tracked, upstream, disk_files(claude_dir))
    version = (claude_dir / "VERSION").read_text(encoding="utf-8").strip()
    include = root / ".worktreeinclude"
    files = {
        claude_dir / ".gitignore": "".join(
            f"{line}\n" for line in ignore_lines(version, entries, keep)
        ),
        include: worktreeinclude_text(_read_text(include), entries),
    }
    kept_skills = sorted(
        entry.split("/")[1]
        for entry in set(framework_entries(upstream, [])) - set(entries)
        if entry.startswith("skills/") and entry.endswith("/")
    )
    modified = [r for r in changed if not r.startswith("skills/")]
    return _IgnorePlan(files, modified, kept_skills)


def _write_ignore_files(root: Path, files: dict[Path, str]) -> None:
    """寫檔並印出各檔增減的行。"""
    # 原內容在寫任何檔之前解碼，解不開就停下
    originals = {path: _read_text(path).splitlines() for path in files}
    _write_all(files)
    for path, text in files.items():
        before = originals[path]
        after = text.splitlines()
        removed = [f"  - {line}" for line in before if line not in set(after)]
        added = [f"  + {line}" for line in after if line not in set(before)]
        name = path.relative_to(root).as_posix()
        print_color(f"{name}：增 {len(added)} 行、減 {len(removed)} 行")
        for line in removed + added:
            print_color(line)


def _write_framework_ignore(root: Path, temp_dir: Path) -> None:
    sha = _installed_version_sha(temp_dir, root / ".claude")
    plan = _plan_framework_ignore(root, temp_dir, sha)
    for rel in plan.modified:
        print_color(f"[WARNING] 忽略後這些修改不會進版控: .claude/{rel}", "yellow")
    _write_ignore_files(root, plan.files)
    if plan.kept_skills:
        print_color(
            "保留追蹤、之後拉取不更新的框架 skill: " + ", ".join(plan.kept_skills), "yellow"
        )
    _report_ignored_project_files(root, temp_dir, sha)


def _print_ignored_query(root: Path, candidates: list[str]) -> None:
    """candidates 中會被 git 忽略者逐一印 [WARNING]；查詢失敗印原因。"""
    try:
        hits = ignored_project_files(root, candidates)
    except (InstallRefused, OSError) as exc:
        print_color(f"[WARNING] 無法查詢哪些專案檔會被 git 忽略：{exc}", "yellow")
        return
    if not hits:
        return
    print_color(
        "[WARNING] 下列專案檔會被 git 忽略，不會進版控，其他機器也拿不到：", "yellow"
    )
    for rel in hits:
        print_color(f"  .claude/{rel}")
    print_color(
        "要保留：git add -f 這些檔後重跑 --write-framework-ignore；仍列出時，"
        "檢查專案根 .gitignore 或 git 全域忽略設定是否也忽略了它們。",
        "yellow",
    )


def _report_ignored_project_files(root: Path, temp_dir: Path, sha: str) -> None:
    """核對上游清單以外的專案檔是否被忽略；不影響結束碼。"""
    claude_dir = root / ".claude"
    try:
        upstream = {r.casefold() for r in upstream_file_list(temp_dir, sha)}
        files = {
            *disk_files(claude_dir),
            *tracked_files(root),
            *skill_project_files(claude_dir),
        }
    except (InstallRefused, BaseBlobReadError, OSError) as exc:
        print_color(f"[WARNING] 無法查詢哪些專案檔會被 git 忽略：{exc}", "yellow")
        return
    _print_ignored_query(root, sorted(f for f in files if f.casefold() not in upstream))


def _refresh_framework_ignore(root: Path, temp_dir: Path, sha: str, install: bool) -> None:
    """拉取寫入成功後重寫忽略清單並核對專案檔；沒有工具標頭的專案不寫、不提示。

    --install 只核對、不重寫（兩檔由 git 帶來）。
    """
    if not _has_tool_header(root):
        return
    if not install:
        try:
            _write_ignore_files(root, _plan_framework_ignore(root, temp_dir, sha).files)
        except (
            ValueError, OSError, InstallRefused, BaseBlobReadError,
            FlagStopped, RestoreFailed,
        ) as exc:
            # 框架檔已寫入、拉取本身成功；清單沒更新須讓使用者看到
            sys.stderr.write(
                f"[sync-pull] 忽略清單未重寫（{exc}）；排除原因後執行 "
                "--write-framework-ignore\n"
            )
    _report_ignored_project_files(root, temp_dir, sha)


def _track_skill(root: Path, name: str) -> None:
    """把框架 skill 從兩份忽略清單移除並暫存，改由專案追蹤。"""
    ignore = root / ".claude" / ".gitignore"
    include = root / ".worktreeinclude"
    before = {ignore: _read_text(ignore), include: _read_text(include)}
    if not (has_header(before[ignore]) and has_block(before[include])):
        raise FlagStopped("還沒有寫入框架忽略清單，先執行 --write-framework-ignore。")
    if name != Path(name).name or not lists_skill(before[ignore], name):
        raise FlagStopped(
            f"忽略清單沒有 /skills/{name}/，它可能已由專案追蹤，或不是框架的 skill。"
        )
    if not (root / ".claude" / "skills" / name).is_dir():
        raise FlagStopped(f"磁碟上沒有 .claude/skills/{name}/。")
    originals = _write_all({p: drop_skill(text, name) for p, text in before.items()})
    paths = [f".claude/skills/{name}", ".claude/.gitignore", ".worktreeinclude"]
    # 有路徑被別的規則忽略時，git add 會暫存其餘路徑才失敗；先 dry-run 判定
    added = run_git(["add", "--dry-run", "--", *paths], cwd=str(root))
    if not added.returncode:
        added = run_git(["add", "--", *paths], cwd=str(root))
    if added.returncode:
        _restore(originals)
        raise FlagStopped(f"git add 失敗：{added.stderr.strip()}")
    print_color(
        "已改為由專案追蹤。執行 uv run .claude/scripts/sync-claude-pull.py --commit-delta "
        f"提交；之後的修改以 skill-sync push {name} 送回上游",
        "green",
    )


def _with_upstream_clone(root: Path, action) -> None:
    temp_dir = Path(tempfile.mkdtemp())
    try:
        clone_repo(temp_dir)
        action(root, temp_dir)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _run_ignore_flag(args: argparse.Namespace) -> int:
    """執行三個忽略清單旗標之一，傳回結束碼。"""
    root = find_project_root()
    try:
        if args.list_local_changes:
            _with_upstream_clone(root, _list_local_changes)
            return 0
        _require_main_checkout(root)
        if args.track_skill is not None:
            _track_skill(root, args.track_skill)
            return 0
        _require_claude_not_ignored(root)
        # 解不開或標記不成對時不必 clone
        _read_text(root / ".claude" / ".gitignore")
        has_block(_read_text(root / ".worktreeinclude"))
        _with_upstream_clone(root, _write_framework_ignore)
    except ValueError:  # 只有標記解析會拋
        print_color(f"已停下，未改動任何檔：{_UNPAIRED_MARKERS}", "red")
        return 1
    except (FlagStopped, InstallRefused, BaseBlobReadError, OSError) as stopped:
        print_color(f"已停下，未改動任何檔：{stopped}", "red")
        return 1
    except RestoreFailed as failed:
        print_color(f"寫檔失敗，下列檔案無法還原，請自行檢查：{failed}", "red")
        return 1
    except subprocess.TimeoutExpired:
        print_color(f"git clone 超時（{GIT_CLONE_TIMEOUT_SECONDS} 秒），請檢查網路連線", "red")  # i18n-exempt
        return 1
    return 0


def _update_project_templates(temp_dir: Path, project_root: Path) -> None:
    """更新專案模板檔案。

    從遠端 repo 的 project-templates 目錄更新 FLUTTER.md。
    不覆蓋根目錄的 CLAUDE.md（保留專案特定配置）。

    參數:
        temp_dir: 臨時目錄（含遠端 repo 內容）
        project_root: 專案根目錄
    """
    templates_dir = temp_dir / "project-templates"
    if templates_dir.is_dir():
        print_color("更新專案模板檔案...")
        src_flutter = templates_dir / "FLUTTER.md"
        if src_flutter.exists():
            if link_target(project_root / "FLUTTER.md") is not None:
                print_color("   FLUTTER.md 是連結，未更新（不改連結指向的檔）", "yellow")
            else:
                shutil.copy2(src_flutter, project_root / "FLUTTER.md")
                print_color("   已更新 FLUTTER.md", "green")
        print_color("   注意: CLAUDE.md 未被覆蓋（保留專案特定配置）")


MISSING_PREVIEW_LIMIT = 50

# 未納入版控的一般拉取成功後，main 結尾印給其他機器用的安裝命令
_INSTALL_HINT: list[str] = []
# 框架未納入版控而衝突未解的檔；非空時不印成功、結束碼 1
_UNRESOLVED: list[str] = []


def _report_framework_incomplete(incomplete: FrameworkIncomplete) -> None:
    """印缺檔清單（最多 MISSING_PREVIEW_LIMIT 筆）、補法與備份位置。"""
    count = len(incomplete.missing)
    print_color(f"拉取失敗：框架缺 {count} 個檔，未推進基準點（sync-base.json 未更動）。", "red")  # i18n-exempt
    for rel in incomplete.missing[:MISSING_PREVIEW_LIMIT]:
        print_color(f"  + {rel}")
    if count > MISSING_PREVIEW_LIMIT:
        print_color(f"  …另有 {count - MISSING_PREVIEW_LIMIT} 個")  # i18n-exempt
    if incomplete.version_missing and incomplete.untracked:
        remedy = f"這台機器沒有裝好框架，執行：{install_command(incomplete.target_sha)}"  # i18n-exempt
    elif incomplete.version_missing:
        remedy = (  # i18n-exempt
            f"這台機器沒有裝好框架。在暫存目錄執行 git clone {REPO_URL}，"
            f"再 git checkout {incomplete.target_sha}，把上列檔案複製進 .claude/，然後重跑本命令。"
        )
    else:
        remedy = (  # i18n-exempt
            "不要的檔列進 .claude/sync-preserve.yaml；要的檔自上游 "
            f"{incomplete.target_sha[:12]} 複製進 .claude/。把 .claude/ 的變更提交後重跑本命令。"
        )
    print_color(f"處置：{remedy}", "yellow")  # i18n-exempt
    print_color(f"備份位置: {incomplete.backup_dir}", "yellow")  # i18n-exempt


def _finalize_sync(backup_dir: Path) -> None:
    """完成同步並輸出提示訊息。

    顯示成功訊息、備份位置和初始化提示。

    參數:
        backup_dir: 備份目錄路徑
    """
    if _UNRESOLVED:
        print_color("拉取未完成：有衝突待人工處理（見上方清單）", "red")
    else:
        print_color("成功拉取 .claude 更新！", "green")
    print_color(f"備份位置: {backup_dir}", "green")
    print_color("請檢查變更並測試 Hook 系統是否正常運作", "green")
    print_color(f"如需還原，執行: cp -r {backup_dir}/.claude .")
    print()
    print_color("=== 新專案初始化提示 ===")
    print_color("如果是新專案，依 .claude/README.md 〈首次安裝〉進行。")


def _validate_environment(project_root: Path) -> None:
    """驗證專案環境和本地狀態。

    檢查專案根目錄有效性和本地未提交變更。若檢查失敗則終止程式。

    參數:
        project_root: 專案根目錄路徑

    異常:
        呼叫 sys.exit(1)，若檢查失敗則終止程式
    """
    print_color("檢查本地狀態...", "yellow")
    check_uncommitted_changes(project_root)


def _clone_and_backup(
    project_root: Path,
    confirm_overlay: bool | str = False,
    bump_target: object = _BUMP_NOT_SET,
    install: bool = False,
) -> tuple[Path, Path]:
    """克隆遠端 repo 並執行備份和同步。

    建立臨時目錄、克隆遠端 repo、執行備份和同步操作。
    返回臨時目錄和備份目錄路徑。

    參數:
        project_root: 專案根目錄路徑
        confirm_overlay: 全量 overlay 是否已明示確認（--confirm-overlay）
        bump_target: --bump 目標，原樣傳給 _sync_with_backup（見該函式說明）

    傳回:
        tuple[Path, Path]: (臨時目錄路徑, 備份目錄路徑)

    異常:
        subprocess.TimeoutExpired: 若克隆超過設定的超時時間
    """
    print_color("從獨立 repo 拉取更新...", "yellow")
    temp_dir = Path(tempfile.mkdtemp())
    clone_repo(temp_dir)
    untracked_before = _untracked_claude_files(project_root)
    try:
        backup_dir = _sync_with_backup(
            project_root, temp_dir, confirm_overlay, bump_target, install
        )
    except ScriptUpgradeRerun as rerun:
        rerun.temp_dir = temp_dir
        raise
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    finally:
        # 衝突與缺檔也會留下新檔，之後同樣以 --commit-delta 提交
        _record_pulled_files(project_root, untracked_before)
    return temp_dir, backup_dir


BACKUP_DIR_PREFIX = "claude-backup-"
DEFAULT_BACKUP_RETENTION_DAYS = 7


def cleanup_old_backups(retention_days: int = DEFAULT_BACKUP_RETENTION_DAYS,
                        temp_root: Path | None = None) -> int:
    """清理系統 temp 目錄下超過保留期的 claude-backup-* 備份目錄。

    僅刪除符合 claude-backup-* 前綴且 mtime 超過 retention_days 的目錄。
    符號連結、其他前綴目錄、rmtree 失敗皆跳過並 log warning。

    參數:
        retention_days: 保留天數（含），預設 7 天
        temp_root: 掃描根目錄，預設 tempfile.gettempdir()

    傳回:
        已刪除的目錄數量
    """
    if temp_root is None:
        temp_root = Path(tempfile.gettempdir())

    if not temp_root.exists() or not temp_root.is_dir():
        print_color(f"   系統 temp 目錄不存在或無法存取: {temp_root}", "yellow")
        return 0

    cutoff = time.time() - retention_days * 86400
    removed_count = 0

    try:
        entries = list(temp_root.iterdir())
    except (OSError, PermissionError) as exc:
        print_color(f"   無法列出 temp 目錄: {exc}", "yellow")
        return 0

    for entry in entries:
        if not entry.name.startswith(BACKUP_DIR_PREFIX):
            continue
        if entry.is_symlink():
            # 安全起見不刪符號連結
            continue
        if not entry.is_dir():
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError as exc:
            print_color(f"   無法讀取 mtime: {entry} ({exc})", "yellow")
            continue
        if mtime >= cutoff:
            continue
        try:
            shutil.rmtree(entry)
            removed_count += 1
        except OSError as exc:
            print_color(f"   無法刪除 {entry}: {exc}", "yellow")

    return removed_count


def _entries_without_links(root: Path) -> tuple[list[Path], list[Path]]:
    """root 下的 (檔, 目錄)，各自排序；不含連結，也不進入連結資料夾。"""
    files: list[Path] = []
    dirs: list[Path] = []
    for base, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if link_target(Path(base) / d) is None]
        dirs += [Path(base) / d for d in dirnames]
        files += [Path(base) / f for f in filenames if link_target(Path(base) / f) is None]
    return sorted(files), sorted(dirs)


def cleanup_legacy_github_dir(claude_dir: Path, temp_dir: Path) -> list[str]:
    """清除與 canonical 相同的 .claude/.github/ 殘留。

    來源依可觀測事實區分：.claude/.git 存在視為直接 clone canonical 帶入；
    否則為舊版 pull 或手動複製帶入（中性描述）。

    與 canonical 根目錄 .github/ 同路徑且內容相同者刪除；內容不同或 canonical 無此檔者
    視為 consumer 自有，保留並輸出提示。傳回被保留的相對路徑清單。
    """
    legacy = claude_dir / ".github"
    if link_target(legacy) is not None:
        print_color("   .claude/.github 是連結，不清理", "yellow")
        return []
    if not legacy.is_dir():
        return []
    canonical = temp_dir / ".github"
    if (claude_dir / ".git").exists():
        origin = "直接 clone canonical 帶入"
    else:
        origin = "與 canonical 範本相同的殘留（舊版 pull 或手動複製帶入）"
    kept: list[str] = []
    files, dirs = _entries_without_links(legacy)
    for path in files:
        rel = path.relative_to(legacy)
        ref = canonical / rel
        if _is_git_tracked(f".claude/.github/{rel.as_posix()}", claude_dir.parent):
            # 上游：受追蹤的檔是 canonical .github 的來源，刪除會連帶刪 canonical 範本
            print_color(f"   保留受 git 追蹤的 .claude/.github/{rel.as_posix()}", "green")
            continue
        # 會刪使用者的檔：不用 _files_differ（大檔只比大小），要確認內容相同
        if ref.is_file() and (
            filecmp.cmp(path, ref, shallow=False) or _differs_only_by_crlf(ref, path)
        ):
            path.unlink()
            print_color(f"   已清除 {origin}的 .claude/.github/{rel.as_posix()}", "green")
        else:
            kept.append(rel.as_posix())
            print_color(
                f"   保留 .claude/.github/{rel.as_posix()}（與 canonical 範本不同或為自有檔，請自行確認）",
                "yellow",
            )
    for d in reversed(dirs):
        if not any(d.iterdir()):
            d.rmdir()
    if legacy.is_dir() and not any(legacy.iterdir()):
        legacy.rmdir()
    return kept


def _complete_sync(
    temp_dir: Path, project_root: Path, backup_dir: Path, update_templates: bool = True
) -> None:
    """完成同步：更新專案模板和輸出結果。

    更新專案模板檔案、清理臨時目錄、輸出完成訊息。

    參數:
        temp_dir: 臨時目錄路徑
        project_root: 專案根目錄路徑
        backup_dir: 備份目錄路徑
        update_templates: --install 傳 False（只裝框架，不動專案根目錄的檔）
    """
    if update_templates:
        _update_project_templates(temp_dir, project_root)
    cleanup_legacy_github_dir(project_root / ".claude", temp_dir)
    collect_upstream_status_summary(temp_dir, project_root)
    collect_upstream_registrations(temp_dir)
    shutil.rmtree(temp_dir, ignore_errors=True)

    # 清理超期 backup_dir
    print_color("清理超期備份目錄...")
    removed = cleanup_old_backups(DEFAULT_BACKUP_RETENTION_DAYS)
    if removed > 0:
        print_color(f"   已清理 {removed} 個超過 {DEFAULT_BACKUP_RETENTION_DAYS} 天的備份目錄", "green")
    else:
        print_color(f"   無超過 {DEFAULT_BACKUP_RETENTION_DAYS} 天的備份需清理", "green")

    _finalize_sync(backup_dir)


def _run_git(root: Path, *args: str, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    """在 root 執行 git（bytes 輸出），不拋例外，由呼叫端判讀 returncode。"""
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, input=input_bytes)


def _git_text(root: Path, *args: str) -> str:
    return _run_git(root, *args).stdout.decode("utf-8", "replace").strip()


_CLAUDE_DELTA_PATHSPEC = (".claude", ":(exclude).claude/.sync-conflicts")
# 已寫過框架忽略清單的專案，它與 .claude/.gitignore 成對產生，屬同一份 delta
_INCLUDE_FILE = ".worktreeinclude"


def _nul_paths(output: bytes) -> list[bytes]:
    return [p for p in output.split(b"\0") if p]


def _untracked_claude_files(root: Path) -> set[str] | None:
    """.claude/ 下未追蹤且沒有被忽略的檔（相對 root）；git 失敗回 None。"""
    listed = _run_git(
        root, "ls-files", "-z", "-o", "--exclude-standard", "--", *_CLAUDE_DELTA_PATHSPEC
    )
    if listed.returncode:
        return None
    return {p.decode("utf-8", "replace") for p in _nul_paths(listed.stdout)}


def _is_unsynced(rel: str) -> bool:
    """rel（相對 root）在 .claude/ 內而拉取不會寫入。"""
    return should_exclude(Path(rel).relative_to(".claude"))


def _is_project_owned(rel: str) -> bool:
    """不同步、但專案要進版控的檔：同步宣告、.gitignore、project-integration/。

    其中的憑證、快取仍屬不提交的檔：遮去專案層名稱後還命中排除清單者不算。
    """
    parts = Path(rel).relative_to(".claude").parts
    if not parts:  # .claude 本身（未追蹤的連結）
        return False
    if parts[0] in PER_PROJECT_ROOT_FILES:
        return True
    masked = ["_" if part in PER_PROJECT_PATTERNS else part for part in parts]
    return masked != list(parts) and not should_exclude(Path(*masked))


def _record_pulled_files(root: Path, before: set[str] | None) -> None:
    """記下本次拉取新帶入的未追蹤檔；前次帶入而仍未提交的一併保留。"""
    now = _untracked_claude_files(root)
    if before is None or now is None:
        return
    brought = {rel for rel in now - before if not _is_unsynced(rel)}
    if brought:  # 沒有帶入新檔（含寫入前就停下）時不動紀錄
        write_pulled_untracked(root, brought | (now & read_pulled_untracked(root)))


class _ForeignFiles(NamedTuple):
    """不屬於本次拉取的未追蹤檔。"""

    kept: list[str]  # 備份、日誌、狀態檔、憑證：留在原位，不提交
    owned: list[str]  # 專案自己要進版控的檔：停手
    unknown: list[str]  # 其餘：停手


def _foreign_files(root: Path, untracked: set[str], migrated: bool) -> _ForeignFiles:
    # 拉取會產生這兩個檔，而它們在排除清單內，不會出現在紀錄裡
    generated = {".claude/sync-base.json"} | ({".claude/.gitignore"} if migrated else set())
    others = sorted(untracked - read_pulled_untracked(root) - generated)
    owned = [rel for rel in others if _is_project_owned(rel)]
    kept = [rel for rel in others if _is_unsynced(rel) and rel not in owned]
    return _ForeignFiles(kept, owned, [r for r in others if r not in owned and r not in kept])


def _preview_lines(files: list[str]) -> list[str]:
    lines = [f"  {rel}" for rel in files[:MISSING_PREVIEW_LIMIT]]
    if len(files) > MISSING_PREVIEW_LIMIT:
        lines.append(f"  …另有 {len(files) - MISSING_PREVIEW_LIMIT} 個")
    return lines


def _add_command_lines(root: Path, files: list[str]) -> list[str]:
    """把 files 寫進 git 目錄的清單檔，回傳以它執行 git add 的說明。

    廣域 add 守衛會擋下含萬用字元或目錄（獨立的 git repo）的清單，這些條目另列。
    """
    listable = [rel for rel in files if is_literal_pathspec_token(rel) and "\n" not in rel]
    others = [rel for rel in files if rel not in listable]
    lines = []
    if others:
        lines += [
            f"{len(others)} 個檔名含特殊字元或本身是獨立的 git repo，不在下述清單內，請自行處理：",
            *_preview_lines(others),
        ]
    path = git_private_path(root, "claude-sync-untracked-files")
    if path is None or not listable:
        return lines
    try:
        path.write_text("".join(f"{rel}\n" for rel in listable), encoding="utf-8")
    except OSError as exc:
        return [*lines, f"清單檔寫不進去（{exc}），請依上列檔名自行 git add。"]
    return [
        *lines,
        f"檔案多時：完整清單在 {path}，刪去不要提交的行，再於專案根目錄執行：",
        f'    git add --pathspec-from-file="{path.as_posix()}"',
        "加入後重跑 --commit-delta。",  # 不讓命令是最後一行：顏色重設碼會接在行尾
    ]


def _foreign_files_message(root: Path, foreign: _ForeignFiles) -> str:
    """停手訊息：分類列檔、處置，以及一次加入的命令。"""
    lines = ["有未追蹤檔沒有處理，沒有提交任何檔。"]
    if foreign.owned:
        lines.append(f"{len(foreign.owned)} 個是專案自己的檔，要進版控：")
        lines += _preview_lines(foreign.owned)
    if foreign.unknown:
        lines.append(f"{len(foreign.unknown)} 個不在本次拉取的紀錄內：")
        lines += _preview_lines(foreign.unknown)
        lines.append("（其中若有新增的框架檔，代表這次拉取由不寫紀錄的舊版腳本執行；那些檔也要提交。）")
    lines.append("要提交的先 git add；不要提交的移出 .claude/ 或寫進 .gitignore。處理完重跑。")
    return "\n".join(lines + _add_command_lines(root, sorted(foreign.owned + foreign.unknown)))


def _staged_deletes_on_disk(root: Path) -> list[str]:
    """.claude/ 下已暫存刪除、磁碟上卻還在的檔（停止追蹤），不論是否被忽略。"""
    deleted = _nul_paths(_run_git(
        root, "diff", "--cached", "--name-only", "-z", "--no-renames", "--relative",
        "--diff-filter=D", "--", ".claude",
    ).stdout)
    if not deleted:
        return []
    # 只改大小寫的檔在不分大小寫的檔案系統上仍讀得到舊名，不算
    tracked = {
        p.decode("utf-8", "replace").casefold()
        for p in _nul_paths(_run_git(root, "ls-files", "-z", "--", ".claude").stdout)
    }
    names = [p.decode("utf-8", "replace") for p in deleted]
    return [
        rel for rel in names
        if rel.casefold() not in tracked
        and ((root / rel).is_symlink() or (root / rel).is_file())
    ]


def _list_unstaged_claude_delta(
    root: Path, pathspec: tuple[str, ...], kept: frozenset[str]
) -> list[bytes]:
    """列出 pathspec 下尚未暫存的 delta 路徑（含修改、刪除、新增），不含 kept。"""
    listed = _nul_paths(_run_git(
        root, "ls-files", "-z", "-m", "-d", "-o", "--exclude-standard",
        "--", *pathspec,
    ).stdout)
    return [p for p in listed if p.decode("utf-8", "replace") not in kept]


def _list_staged_paths(root: Path, *pathspec: str) -> list[bytes]:
    """列出 index 相對 HEAD 有變更的路徑（含已暫存刪除）。"""
    return _nul_paths(_run_git(
        root, "diff", "--cached", "--name-only", "-z", "--no-renames", "--", *pathspec,
    ).stdout)


def _list_claude_delta(
    root: Path, pathspec: tuple[str, ...], kept: frozenset[str]
) -> list[bytes]:
    """列出本次 pull 的 delta 路徑（已暫存與未暫存的聯集）。"""
    staged = _list_staged_paths(root, *pathspec)
    return sorted(set(_list_unstaged_claude_delta(root, pathspec, kept)) | set(staged))


def _include_deleted(root: Path) -> bool:
    """.worktreeinclude 有已暫存或未暫存的刪除。"""
    return any(
        _run_git(root, "diff", *cached, "--name-only", "--diff-filter=D", "--", _INCLUDE_FILE).stdout
        for cached in ((), ("--cached",))
    )


def commit_delta(project_root: Path, short_sha: str) -> int:
    """在 consumer main 提交含 core .py 的 pull delta（issue #168）。

    Why：主 checkout 守衛拒絕 main 上的 core .py 一般提交；合併提交
    （MERGE_HEAD 存在）是守衛既有豁免。流程：暫時 worktree 以 apply --index
    落地 delta 並提交 -> 主 checkout stash delta -> merge --no-ff -> 核對三方
    tree 一致才清理。
    Consequence：任一步失敗即停手保留 stash／worktree／分支並回報，不丟 delta。
    Action：成功傳回 0；失敗傳回 1，訊息含現場位置。
    """
    root = project_root

    def fail(msg: str) -> int:
        print_color(f"commit-delta 中止：{msg}", "red")  # i18n-exempt
        return 1

    # 同步提交的 patch 取自整個 index，.claude/ 以外的暫存內容會一併帶入
    migrated = _has_tool_header(root)
    included = (_INCLUDE_FILE,) if migrated else ()
    pathspec = (*_CLAUDE_DELTA_PATHSPEC, *included)
    outside = _list_staged_paths(
        root, ":/", ":(exclude).claude", *(f":(exclude){p}" for p in included)
    )
    if outside:
        listed = "\n".join(f"  {p.decode('utf-8', 'replace')}" for p in outside)
        return fail(  # i18n-exempt
            f"index 有 .claude/ 以外的暫存變更，請先提交或取消暫存後重跑：\n{listed}"
        )

    if migrated and _include_deleted(root):
        return fail(  # i18n-exempt
            f"{_INCLUDE_FILE} 被刪除。還原它，或把刪除另行提交後重跑。"
        )

    still_there = _staged_deletes_on_disk(root)
    if still_there:
        lines = [
            f"{len(still_there)} 個檔已暫存刪除，磁碟上卻還在（停止追蹤）：",
            *_preview_lines(still_there),
            "先另行提交這些刪除，或以 git restore --staged 取消，再重跑。",
        ]
        if any(rel.endswith(".py") for rel in still_there):
            lines.append(
                "其中有 .py：在 main 另行提交會被守衛擋下，先以 git restore --staged 取消，"
                "重跑以提交拉取內容後，再另外處理停止追蹤。"
            )
        return fail("\n".join(lines))
    untracked = _untracked_claude_files(root)
    if untracked is None:
        return fail("git ls-files 失敗，無法列出未追蹤檔。未改動任何檔。")
    if ".claude/" in untracked:  # git 以結尾斜線表示未追蹤的巢狀 repo
        return fail(
            ".claude/ 本身是獨立的 git repo，專案的 repo 提交不到裡面的檔。"
            "先把 .claude/.git 移到專案外再重跑。未改動任何檔。"
        )
    foreign = _foreign_files(root, untracked, migrated)
    if foreign.owned or foreign.unknown:
        return fail(_foreign_files_message(root, foreign))
    if foreign.kept:
        print_color(f"{len(foreign.kept)} 個不同步的未追蹤檔沒有提交，留在原位：", "yellow")
        for line in _preview_lines(foreign.kept):
            print_color(line)
    kept = frozenset(foreign.kept)

    delta = _list_claude_delta(root, pathspec, kept)
    if not delta:
        print_color("沒有 .claude/ 下的 delta，無需提交")  # i18n-exempt
        return 0
    stashed = [".claude"]
    if _INCLUDE_FILE.encode() in delta and migrated:
        stashed.append(_INCLUDE_FILE)
        print_color(f"一併提交 {_INCLUDE_FILE}")  # i18n-exempt

    # 只 add 未暫存部分：已暫存刪除的路徑不存在於工作區與 index，add 會失敗
    unstaged = _list_unstaged_claude_delta(root, pathspec, kept)
    if unstaged and _run_git(
        root, "add", "--pathspec-from-file=-", "--pathspec-file-nul",
        input_bytes=b"\0".join(sorted(set(unstaged))),
    ).returncode:
        return fail("git add 失敗")  # i18n-exempt
    patch = _run_git(root, "diff", "--cached", "--binary").stdout
    staged_tree = _git_text(root, "write-tree")
    branch = f"chore/sync-{short_sha}"
    wt_dir = Path(tempfile.mkdtemp(prefix="sync-commit-delta-"))
    wt = wt_dir / "wt"
    msg = f"chore(sync): pull .claude 更新（上游 {short_sha}）"  # i18n-exempt

    if _run_git(root, "worktree", "add", "-q", "-b", branch, str(wt), "HEAD").returncode:
        _run_git(root, "reset", "-q")
        shutil.rmtree(wt_dir, ignore_errors=True)
        return fail(f"建立 worktree/分支 {branch} 失敗（分支已存在？）")  # i18n-exempt
    if _run_git(wt, "apply", "--index", "--binary", input_bytes=patch).returncode:
        return fail(f"worktree 套用 delta 失敗，現場保留：{wt}")  # i18n-exempt
    if _git_text(wt, "write-tree") != staged_tree:
        return fail(f"worktree tree 與 delta tree 不一致，現場保留：{wt}")  # i18n-exempt
    if _run_git(wt, "commit", "-q", "-m", msg).returncode:
        return fail(f"worktree 提交失敗，現場保留：{wt}")  # i18n-exempt

    # delta 此時全在 index；不帶 --include-untracked，未追蹤檔才不會隨 stash drop 遺失
    stash = _run_git(root, "stash", "push", "-q", "--", *stashed)
    if stash.returncode:
        return fail(f"stash delta 失敗，現場保留：{wt}")  # i18n-exempt
    stash_index_tree = _git_text(root, "rev-parse", "stash@{0}^2^{tree}")
    merge = _run_git(root, "merge", "--no-ff", "-q", "-m", msg, branch)
    if merge.returncode:
        return fail(  # i18n-exempt
            "merge 失敗；delta 仍在 stash@{0}，請 git merge --abort 後處理。"
            + merge.stderr.decode("utf-8", "replace")
        )
    head_tree = _git_text(root, "rev-parse", "HEAD^{tree}")
    wt_tree = _git_text(wt, "rev-parse", "HEAD^{tree}")
    if not (head_tree == wt_tree == stash_index_tree):
        return fail("HEAD／worktree／stash 三方 tree 不一致，保留 stash 與 worktree 供核對")  # i18n-exempt

    _run_git(root, "stash", "drop", "-q")
    write_pulled_untracked(root, set())
    _run_git(root, "worktree", "remove", "--force", str(wt))
    _run_git(root, "branch", "-q", "-d", branch)
    shutil.rmtree(wt_dir, ignore_errors=True)
    print_color(f"delta 已以合併提交落地：{msg}", "green")  # i18n-exempt
    return 0


def _commit_delta_short_sha(project_root: Path) -> str:
    """提交訊息用的上游 short sha：取 sync-base.json 的基準點，缺值用 unknown。"""
    base = read_base_sha(project_root / ".claude")
    return base[:7] if base else "unknown"


def parse_args(argv: list[str]) -> argparse.Namespace:
    """以 argparse 解析命令列參數（PC-V1-001 / IMP-BAL-002 同家族防護）。

    Why：舊版手動 argv 比對（`if "--audit" in argv` / `if "--bump" in argv`）
    對 `--help` 與未知旗標 fail-open，兩者皆會落入正常同步主流程，觸發真實
    不可逆 pull（PM 於 ccsession worktree 實測：`--help` 未印用法，直接輸出
    「開始從獨立 repo 拉取 .claude 更新...」，clone / 套 delta / 寫 base SHA
    皆會執行，僅因當次工作區有未提交變更觸發前置檢查才停下）。與 push 端
    v1.48.6 誤推（PC-V1-001）同家族根因，push 端已用 argparse 防護
    （`sync-claude-push.py::parse_args`），pull 端此前未套用。

    Consequence：缺此防護時，使用者敲 `sync-pull --help` 期望看用法，實際
    觸發一次真實 clone + delta 套用 + base SHA 寫入的不可逆同步。

    Action：main 改呼叫本函式取結構化參數；`--help`（exit 0）/ 未知旗標
    （exit 2）皆在解析階段中止，不進入 clone。

    參數:
        argv: 不含程式名的參數列（通常為 `sys.argv[1:]`）

    傳回:
        argparse.Namespace: 含
          - audit（bool）：`--audit` 是否出現
          - bump：`_BUMP_NOT_SET`（完全未帶 `--bump`）/ `None`（帶 `--bump`
            但無版本值，代表 latest）/ 版本字串（帶 `--bump <版本>`）

    例外:
        SystemExit: `--help`（code 0）或未知旗標 / 參數錯誤（code 2）時由
            argparse 拋出，呼叫端不應吞掉，使其終止於解析階段不觸發同步。
    """
    parser = argparse.ArgumentParser(
        prog="sync-pull",
        description="從獨立框架 repo 拉取 .claude 更新",  # i18n-exempt
    )
    parser.add_argument(
        "--audit",
        action="store_true",
        help="唯讀孤兒稽核（列本地有上游無之檔），不執行同步主流程",  # i18n-exempt
    )
    parser.add_argument(
        "--bump",
        nargs="?",
        const=None,
        default=_BUMP_NOT_SET,
        metavar="版本",  # i18n-exempt
        help="更新 pinned_version 後重跑同步。無參數 bump 至 latest；帶版本（如 v1.2.0）pin 至該版",  # i18n-exempt
    )
    parser.add_argument(
        "--resolve-done",
        action="store_true",
        help="衝突解完後確認：無殘留標記才把 pending base 升為 base（不 clone、不同步）",  # i18n-exempt
    )
    parser.add_argument(
        "--confirm-overlay",
        nargs="?",
        const=True,
        default=False,
        metavar="SHA",
        help=(  # i18n-exempt
            "全量 overlay 已在呼叫端確認，套用時不再以 y/N 詢問（非互動環境必帶）。"
            "可帶 dry-run 印出的 target SHA：與實際上游 commit 不符即中止（結束碼 10）；"
            "不帶 SHA 則不綁定"
        ),
    )
    parser.add_argument(
        "--commit-delta",
        action="store_true",
        help="在 main 以暫時 worktree + 合併提交落地 .claude/ delta（含 core .py；不 clone、不同步）",  # i18n-exempt
    )
    parser.add_argument(
        "--install",
        action="store_true",
        help="框架未納入版控時，裝入 sync-base.json 鎖定的版本（不推進基準點）",  # i18n-exempt
    )
    parser.add_argument(
        "--list-local-changes",
        action="store_true",
        help="唯讀列出改過的框架檔與自建檔",  # i18n-exempt
    )
    parser.add_argument(
        "--write-framework-ignore",
        action="store_true",
        help="寫入 .claude/.gitignore 與 .worktreeinclude（只在主 checkout 的 main）",  # i18n-exempt
    )
    parser.add_argument(
        "--track-skill",
        metavar="名稱",  # i18n-exempt
        help="把框架 skill 改為由專案追蹤（只在主 checkout 的 main）",  # i18n-exempt
    )
    args = parser.parse_args(argv)
    ignore_flags = sum(
        [args.list_local_changes, args.write_framework_ignore, args.track_skill is not None]
    )
    if ignore_flags > 1 or (ignore_flags and (
        args.audit or args.resolve_done or args.commit_delta or args.install
        or args.confirm_overlay or args.bump is not _BUMP_NOT_SET
    )):
        parser.error(  # i18n-exempt
            "--list-local-changes、--write-framework-ignore、--track-skill 不可與其他模式旗標併用"
        )
    if args.install and (
        args.audit or args.resolve_done or args.commit_delta
        or args.confirm_overlay or args.bump is not _BUMP_NOT_SET
    ):
        parser.error("--install 不可與其他模式旗標併用")  # i18n-exempt
    if args.commit_delta and (args.audit or args.resolve_done or args.bump is not _BUMP_NOT_SET):
        parser.error("--commit-delta 不可與其他模式旗標併用")  # i18n-exempt
    if args.resolve_done and (args.audit or args.bump is not _BUMP_NOT_SET):
        parser.error("--resolve-done 不可與 --audit 或 --bump 併用")  # i18n-exempt
    return args


def _absolute_git_dir(cwd: Path | None) -> Path | None:
    """目前環境下 git 在 cwd 使用的 git 目錄；不在 repo 內回 None。"""
    found = subprocess.run(
        ["git", "rev-parse", "--absolute-git-dir"], cwd=cwd, capture_output=True, text=True
    )
    path = found.stdout.strip()
    return Path(path).resolve() if found.returncode == 0 and path else None


def _drop_inherited_git_env() -> str:
    """移除呼叫端帶入、會改變 git 目標 repo 的環境變數（GIT_DIR、GIT_INDEX_FILE 等）。

    在 git hook 內執行時會繼承這些變數，暫存 clone 的 checkout 會寫進專案的 index。
    清單取自 git 本身；GIT_CONFIG_* 保留，使用者與測試用它導向上游。
    GIT_DIR 指向的 repo 與專案目錄所在的 repo 不同時，清掉它會改到另一個 repo 或讓
    未提交變更的檢查失效，故不繼續。傳回中止原因，可以繼續時為空字串。
    """
    given = os.environ.get("GIT_DIR")
    try:
        before = _absolute_git_dir(None) if given is not None else None
        listed = subprocess.run(
            ["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True
        )
    except OSError as exc:
        return f"無法取得 git 本地環境變數清單：{exc}。未改動任何檔。"
    if listed.returncode != 0:
        return f"無法取得 git 本地環境變數清單：{listed.stderr.strip()}。未改動任何檔。"
    for name in listed.stdout.split():
        if not name.startswith("GIT_CONFIG_"):
            os.environ.pop(name, None)
    if given is None:
        return ""
    after = _absolute_git_dir(find_project_root())
    if after is not None and before == after:
        return ""
    return (
        f"環境變數 GIT_DIR 是 {given}，專案目錄所在的 repo 卻是 {after or '（找不到）'}。"
        "拉取只認專案目錄所在的 repo，不支援以 GIT_DIR 指定。未改動任何檔。\n"
        "處置：要更新專案目錄所在的 repo 時，執行 unset GIT_DIR GIT_WORK_TREE 後重跑；"
        "找不到 repo 時，改在一般 clone 或 git worktree 建立的 checkout 執行。"
    )


def main() -> None:
    """同步 .claude 配置從獨立 repo。

    主要流程：
    1. 找出專案根目錄
    2. 驗證環境和本地狀態
    3. 克隆遠端 repo 並執行備份同步
    4. 完成同步（更新模板、清理、輸出結果）

    旗標：
        --audit         唯讀孤兒稽核（列本地有上游無之檔），不執行同步主流程。
        --bump [版本]   更新 sync-base.json 的 pinned_version 後重跑同步。
                        無參數 = bump 至 latest；帶版本（如 v1.2.0）= pin 至該版。
        --resolve-done  衝突解完後確認：同步範圍內無殘留標記才把 pending base
                        升為 base；有殘留即拒絕（exit 1）並列出檔名。
        --install       框架未納入版控時裝入 sync-base.json 鎖定的版本，不寫基準點。
        --list-local-changes      唯讀列出改過的框架檔與自建檔。
        --write-framework-ignore  寫入 .claude/.gitignore 與 .worktreeinclude。
        --track-skill <名稱>      把框架 skill 改為由專案追蹤（不連網）。

    參數解析改用 argparse：--help 印用法後 exit 0、未知旗標
    exit 2，兩者皆在解析階段中止，不落入下方同步主流程（PC-V1-001 /
    IMP-BAL-002 同家族防護，詳見 parse_args docstring）。
    """
    args = parse_args(sys.argv[1:])
    refused = _drop_inherited_git_env()
    # --resolve-done 沒有待確認的基準點時不需要 git；沒有 git 時照常執行
    if refused and not (args.resolve_done and shutil.which("git") is None):
        sys.stderr.write(f"[sync-pull] 中止：{refused}\n")
        sys.exit(1)

    if args.list_local_changes or args.write_framework_ignore or args.track_skill is not None:
        sys.exit(_run_ignore_flag(args))

    if args.commit_delta:
        root = find_project_root()
        sys.exit(commit_delta(root, _commit_delta_short_sha(root)))

    if args.resolve_done:
        sys.exit(resolve_done(find_project_root() / ".claude"))

    if args.audit:
        run_audit()
        return

    # --bump [版本]：不在此寫 pin；bump 目標往下傳，環境檢查與 tag 解析成功後
    # 才由 _sync_with_backup 寫入（失敗時狀態檔不變）。

    print_color("開始從獨立 repo 拉取 .claude 更新...")

    project_root = find_project_root()
    _validate_environment(project_root)

    # 偵測前次 pull 的衝突殘留（在本次新衝突寫入前列出，避免新舊混雜）
    warn_conflict_residue(project_root / ".claude")
    # 前次衝突輪留下未確認的 pending base 時提示先 --resolve-done（不阻擋）
    warn_pending_base(project_root / ".claude")

    try:
        temp_dir, backup_dir = _clone_and_backup(
            project_root,
            confirm_overlay=args.confirm_overlay,
            bump_target=args.bump,
            **({"install": True} if args.install else {}),
        )
        _complete_sync(temp_dir, project_root, backup_dir, not args.install)
    except subprocess.TimeoutExpired:
        print_color(f"git clone 超時（{GIT_CLONE_TIMEOUT_SECONDS} 秒），請檢查網路連線", "red")  # i18n-exempt
        sys.exit(1)
    except ScriptUpgradeRerun as rerun:
        sys.exit(_rerun_with_upstream_script(rerun, project_root))
    except SyncAborted as aborted:
        if aborted.reason == SyncAborted.SHA_MISMATCH:
            print_color("拉取已中止：--confirm-overlay 綁定的上游 commit 與本次實際 target 不符（上游在兩次執行間有新提交）。", "red")  # i18n-exempt
            print_color(f"新的 target SHA: {aborted.target_sha}；上方為依新 target 重算的 dry-run 清單。", "red")  # i18n-exempt
            print_color("未更新 .claude、未寫入基準點、未執行模板更新。", "red")  # i18n-exempt
            print_color("處置：確認新清單後，以 --confirm-overlay <新 SHA> 重跑。", "red")  # i18n-exempt
        elif aborted.reason == SyncAborted.NON_INTERACTIVE:
            print_color("拉取已中止：全量 overlay 需要確認，但 stdin 不是互動終端機，無法詢問 y/N。", "red")  # i18n-exempt
            print_color("未更新 .claude、未寫入基準點、未執行模板更新。", "red")  # i18n-exempt
            print_color("處置：確認要套用時加上 --confirm-overlay 重跑；或在可互動的終端機重跑並回答 y。", "red")  # i18n-exempt
        else:
            print_color("拉取已中止：全量 overlay 未獲確認（回答非 y，或 stdin 為 EOF）。", "red")  # i18n-exempt
            print_color("未更新 .claude、未寫入基準點、未執行模板更新。", "red")  # i18n-exempt
            print_color("處置：在可互動的終端機重跑並回答 y，或先建立基準點後再拉取。", "red")  # i18n-exempt
        _discard_backup(aborted.backup_dir)
        print_color(f"完整清單檔: {aborted.backup_dir / OVERLAY_LIST_FILE_NAME}（備份已刪除）", "yellow")  # i18n-exempt
        sys.exit(
            EXIT_CONFIRM_REQUIRED
            if aborted.reason in (SyncAborted.NON_INTERACTIVE, SyncAborted.SHA_MISMATCH)
            else 1
        )
    except LinkedTargetError as linked:
        print_color(format_linked_targets(project_root / ".claude", linked.links), "red")
        _discard_backup(linked.backup_dir)
        sys.exit(1)
    except InstallRefused as refused:
        print_color(str(refused), "red")
        sys.exit(1)
    except FrameworkWriteFailed as failed:
        print_color(str(failed), "red")
        print_color(f"備份位置: {failed.backup_dir}", "yellow")  # i18n-exempt
        sys.exit(1)
    except BackupFailed as failed:
        cause = failed.cause
        first = cause.args[0][0] if isinstance(cause, shutil.Error) and cause.args and cause.args[0] else cause
        print_color(f"拉取已中止：備份 .claude 失敗（{first}）", "red")  # i18n-exempt
        print_color(".claude/ 未改動，不完整的備份已刪除。", "red")
        print_color(f"處置：清出 {failed.temp_root} 的空間，或把 TMPDIR、TEMP、TMP 指到空間足夠的磁碟後重跑。", "red")
        sys.exit(1)
    except FrameworkIncomplete as incomplete:
        _report_framework_incomplete(incomplete)
        sys.exit(1)
    except BaseBlobReadError as blob_error:
        # fail-loud 但不印 traceback：訊息已含處置；變更已於 apply 階段回滾
        print_color(str(blob_error), "red")
        sys.stderr.write(f"[sync-pull] 中止：{blob_error}\n")
        sys.exit(1)

    # post-sync: hook-registry.yaml -> settings.json auto-registration
    print_color("Hook 註冊核對...")  # i18n-exempt
    auto_register_hooks(project_root)
    report_unregistered_upstream_hooks(project_root)

    # post-sync: 專案 hook 清冊 -> settings.local.json（與 SessionStart 共用同一函式）
    rebuild_local_hooks_from_registry(project_root)

    # post-sync 安全網：settings.local.json 不該含 hook（issue #11，warn-only）
    verify_local_settings_no_hooks(project_root)

    # post-sync runtime 驗證：偵測 py_compile 無法捕捉的 import 斷裂（issue #10）
    import_rc = verify_hook_imports(project_root)
    if import_rc != 0:
        sys.exit(import_rc)

    marker_rc = check_conflict_marker_residue(project_root / ".claude")
    if marker_rc != 0:
        sys.exit(marker_rc)
    if _UNRESOLVED:
        sys.stderr.write(
            f"[sync-pull] {len(_UNRESOLVED)} 個檔案衝突未解，pull 判定失敗。\n"
        )
        sys.exit(1)

    record_missing_pyyaml_unverified()
    report_unverified_summary()
    report_upstream_status_summary()
    for command in _INSTALL_HINT:
        print_color(f"其他機器安裝同一版框架: {command}", "green")  # i18n-exempt


def record_missing_pyyaml_unverified() -> None:
    """缺 pyyaml 時 hook 自動登記被跳過（結束碼仍 0），列入結尾未驗證摘要。

    須在 verify_hook_imports 之後呼叫：該函式開頭會清空 _UNVERIFIED_CHECKS。
    """
    if yaml is None:
        _UNVERIFIED_CHECKS.append("hook 自動登記（缺 pyyaml，已跳過）")


def collect_upstream_status_summary(temp_dir: Path, project_root: Path) -> None:
    """clone 目錄刪除前，比對本地與上游 error-patterns，結果暫存供結尾摘要印出。

    判定邏輯在 error-pattern skill 的 upstream_status.py；只讀本地與已 clone 的
    上游樹，不新增網路讀取。skill 檔缺失或比對失敗時寫 stderr 並略過（摘要不影響 exit code）。
    """
    _UPSTREAM_STATUS_LINES.clear()
    lib_path = project_root / ".claude/skills/error-pattern/lib/upstream_status.py"
    try:
        spec = importlib.util.spec_from_file_location("upstream_status", lib_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        status = module.classify(
            project_root / ".claude/error-patterns",
            temp_dir / "error-patterns",  # clone 根即 .claude 內容根
        )
        _UPSTREAM_STATUS_LINES.extend(module.format_summary_lines(status))
    except Exception as exc:  # 摘要為輔助資訊，失敗不阻擋同步，但必須可見
        sys.stderr.write(f"[sync-pull] error-pattern 上游狀態比對略過：{exc}\n")  # i18n-exempt


def report_upstream_status_summary() -> None:
    """於 stderr 末段印出待回報 error-pattern 摘要（無項目則不印）。"""
    for line in _UPSTREAM_STATUS_LINES:
        sys.stderr.write(f"[sync-pull] {line}\n")  # i18n-exempt


def report_unverified_summary() -> None:
    """post-sync 檢查全部跑完後，若有未驗證項目，於 stderr 末段印一行摘要。"""
    if not _UNVERIFIED_CHECKS:
        return
    sys.stderr.write(  # i18n-exempt
        "[sync-pull] 未驗證項目：" + "、".join(_UNVERIFIED_CHECKS) + "\n"
    )


def check_conflict_marker_residue(claude_dir: Path) -> int:
    """pull 收尾安全網：同步範圍內正式檔殘留未解三方合併標記即判定 pull 失敗。

    不只靠 apply_upstream_delta 的 conflicts 清單自我回報（該清單無法涵蓋人工
    手動合併階段誤把標記寫回正式檔的情境）。命中即 stderr 列出檔名並回傳 1，
    stderr 與結束碼兩個管道同時給出訊號。掃描範圍限 pull 同步範圍，
    hook-logs 等非同步範圍檔案不影響結束碼（tarrragon/claude#88）。

    參數:
        claude_dir: .claude 目錄路徑

    傳回:
        int: 0 表示無殘留；1 表示有殘留（已寫 stderr）
    """
    marker_hits = scan_conflict_marker_residue(claude_dir)
    if not marker_hits:
        return 0
    sys.stderr.write(
        f"[sync-pull] 偵測到 {len(marker_hits)} 個正式檔殘留未解三方合併"
        "衝突標記，pull 判定失敗；請依 .claude/commands/sync-pull.md"
        "「衝突解決決策表」逐一處理後再次確認:\n"
    )
    for hit in marker_hits:
        sys.stderr.write(f"  - {hit}\n")
    return 1


if __name__ == "__main__":
    try:
        main()
    except PreserveParseError as preserve_error:
        # fail-loud 但不印 traceback：可讀訊息 + 非 0 結束碼，避免關閉 preserve 保護
        sys.stderr.write(f"[sync-pull] 中止：{preserve_error}\n")
        sys.exit(1)

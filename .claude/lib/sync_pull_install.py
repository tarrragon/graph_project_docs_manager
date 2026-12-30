"""框架未納入版控時的安裝與更新：以磁碟 VERSION 對應的上游 commit 為合併基準。

呼叫端須先把上游 clone（temp_dir）checkout 到本輪目標 commit。
"""

import hashlib
import os
import shlex
import subprocess
from pathlib import Path
from typing import NamedTuple

from lib.sync_conflict_residue import SYNC_CONFLICTS_DIR
from lib.sync_exclude_manifest import (
    LOCAL_ONLY_PATTERNS,
    TOOL_ARTIFACT_PATTERNS,
    _is_skill_path,
    is_preserved as _is_preserved,
    should_exclude_on_pull as should_exclude,
    should_exclude_skill,
)
from lib.sync_pull_audit import _list_base_files
from lib.sync_pull_merge import (
    BaseBlobReadError,
    _apply_renumbered_pc,
    _atomic_write,
    _detect_case_only_renames,
    _ensure_conflicts_dir,
    _find_case_variant_dirent,
    _is_overridden_skill,
    _read_upstream_blob,
    apply_upstream_delta,
    build_local_pc_index,
    compute_upstream_delta,
    prefetch_upstream_blobs,
    print_color,
    resolve_pc_collision,
    run_git,
    three_way_merge_file,
    write_order,
)
from lib.sync_pull_overlay import collect_remote_files
from lib.sync_pull_state import is_base_reachable, read_base_sha

INSTALL_SCRIPT_URL = (
    "https://raw.githubusercontent.com/tarrragon/claude/{sha}/scripts/install-framework.py"
)
# 只有這些根目錄下的框架檔允許專案自行追蹤（自建或改過的 skill、代理人、指令）
PROJECT_TRACKABLE_DIRS = frozenset({"skills", "agents", "commands"})
_ARTIFACT_NAMES = LOCAL_ONLY_PATTERNS | TOOL_ARTIFACT_PATTERNS


class InstallRefused(Exception):
    """開始寫入之前中止；訊息即給使用者的全文。"""

    TRACKED = "安裝已中止：框架已納入這個專案的版控，clone 就有，不需要 --install。"


class FrameworkWriteFailed(Exception):
    """寫入框架檔途中發生 OSError；VERSION 最後寫入，故仍是舊版號。"""

    def __init__(self, path: str, reason: str, old_version: str) -> None:
        super().__init__(
            f"拉取失敗：寫入 {path} 時出錯（{reason}）。.claude/VERSION 仍是 "
            f"{old_version}。排除原因後重跑同一個命令即可。"
        )
        self.backup_dir: Path | None = None


def install_command(sha: str) -> str:
    """其他機器安裝同一版框架的命令。"""
    return f"uv run {INSTALL_SCRIPT_URL.format(sha=sha)}"


def _tracked_files(project_root: Path) -> set[str] | None:
    """git 追蹤的 .claude/ 檔（相對 .claude/）；讀不到回 None。"""
    result = run_git(["ls-files", "-z", "--", ".claude"], cwd=str(project_root))
    if result.returncode != 0:
        return None
    return {p.removeprefix(".claude/") for p in result.stdout.split("\0") if p}


def framework_untracked(project_root: Path, target_files, preserve: set[str]) -> bool:
    """框架是否未納入版控；判定不了一律回 False（走納入版控的既有流程）。

    sync-preserve 列入的追蹤檔不算「追蹤中的框架檔」：等待收錄的本地 error-pattern
    須追蹤並列入清單，上游收錄後進入目標清單，不應讓整個專案改判。
    """
    return _tracked_framework_files(project_root, target_files, preserve) == []


def _tracked_framework_files(
    project_root: Path, target_files, preserve: set[str]
) -> list[str] | None:
    """VERSION 未追蹤時，仍受追蹤的框架檔；VERSION 有追蹤或判定不了回 None。"""
    # .claude 是連結時 git 只看得到連結本身，看不到內容是否受追蹤
    if (project_root / ".claude").is_symlink():
        return None
    version = run_git(
        ["ls-files", "--error-unmatch", ".claude/VERSION"], cwd=str(project_root)
    )
    if version.returncode != 1:
        return None
    tracked = _tracked_files(project_root)
    if tracked is None:
        return None
    return _framework_subset(tracked, target_files, preserve)


def _is_framework_path(rel: str, preserve: set[str]) -> bool:
    """skills／agents／commands 之外、未列保留清單。"""
    top = rel.split("/", 1)[0]
    return top not in PROJECT_TRACKABLE_DIRS and not _is_preserved(rel, preserve)


def _framework_subset(files: set[str], target_files, preserve: set[str]) -> list[str]:
    """files 中屬框架檔者；比對不分大小寫。"""
    targets = {Path(p).as_posix().casefold() for p in target_files}
    return sorted(
        rel
        for rel in files
        if rel.casefold() in targets and _is_framework_path(rel, preserve)
    )


def _untracked_on_disk(
    project_root: Path, target_files, tracked: set[str], preserve: set[str]
) -> list[str]:
    """磁碟上存在而未追蹤的框架檔（VERSION 除外）。"""
    known = {rel.casefold() for rel in tracked}
    return sorted(
        rel
        for rel in {Path(p).as_posix() for p in target_files}
        if rel != "VERSION"
        and rel.casefold() not in known
        and _is_framework_path(rel, preserve)
        and (project_root / ".claude" / rel).is_file()
    )


def _unqueryable(claude_dir: Path, rel: str, tracked: set[str]) -> bool:
    """git check-ignore 拒絕查詢的路徑：位於連結或子模組底下。

    子模組在 ls-files 清單中是單一項目，故上層路徑本身在清單中即是。
    """
    return any(
        parent.as_posix() in tracked or (claude_dir / parent).is_symlink()
        for parent in list(Path(rel).parents)[:-1]
    )


def _git_ignored(project_root: Path, files: list[str]) -> list[str]:
    """files（相對 .claude/）中被 git 忽略者。

    git 拒絕查詢的路徑先排除；其他查詢失敗拋 InstallRefused。
    """
    tracked = _tracked_files(project_root) or set()
    files = [
        r for r in files if not _unqueryable(project_root / ".claude", r, tracked)
    ]
    if not files:
        return []
    result = subprocess.run(
        ["git", "check-ignore", "-z", "--stdin"],
        cwd=project_root,
        input="".join(f".claude/{rel}\0" for rel in files).encode(),
        capture_output=True,
    )
    if result.returncode not in (0, 1):
        reason = result.stderr.decode("utf-8", "replace").strip()
        raise InstallRefused(
            f"拉取已中止：git check-ignore 失敗（結束碼 {result.returncode}）：{reason}\n"
            "未更新 .claude、未寫入基準點。"
        )
    return sorted(
        p.decode("utf-8", "surrogateescape").removeprefix(".claude/")
        for p in result.stdout.split(b"\0")
        if p
    )


class MixedTracking(NamedTuple):
    tracked: list[str]
    untracked: list[str]  # 磁碟上未追蹤的目標框架檔
    version_ignored: bool
    ignored_files: tuple[str, ...] = ()  # VERSION 有追蹤時被忽略的框架檔
    version_preserved: bool = False


def _ignored_under_tracked_version(
    project_root: Path, target_files, preserve: set[str]
) -> MixedTracking | None:
    """VERSION 有追蹤，磁碟上卻有被忽略的框架檔。"""
    if (project_root / ".claude").is_symlink():
        return None
    tracked = _tracked_files(project_root)
    if not tracked or "VERSION" not in tracked:
        return None
    ignored = _git_ignored(
        project_root,
        _untracked_on_disk(project_root, target_files, tracked, preserve),
    )
    if not ignored:
        return None
    # VERSION 即使列在保留清單也要停止追蹤，否則處置一做完仍是混用
    framework = sorted(
        {*_framework_subset(tracked, target_files, preserve), "VERSION"}
    )
    return MixedTracking(
        framework, [], False, tuple(ignored), _is_preserved("VERSION", preserve)
    )


def mixed_tracking(
    project_root: Path, target_files, preserve: set[str]
) -> MixedTracking | None:
    """版控混用的兩種情形；不是回 None。

    VERSION 未追蹤且仍追蹤框架檔，再加 VERSION 被忽略或磁碟上另有未追蹤的框架檔
    （只漏追蹤 VERSION 不算）；或 VERSION 有追蹤而框架檔被忽略。
    """
    tracked = _tracked_framework_files(project_root, target_files, preserve)
    if not tracked:
        return _ignored_under_tracked_version(project_root, target_files, preserve)
    ignored = bool(_git_ignored(project_root, ["VERSION"]))
    untracked = _untracked_on_disk(
        project_root, target_files, _tracked_files(project_root) or set(), preserve
    )
    if not (ignored or untracked):
        return None
    return MixedTracking(tracked, untracked, ignored)


def _write_list(path: Path, files: list[str]) -> str:
    """寫出清單檔，回傳可貼進 shell 的路徑。"""
    path.write_text("".join(f".claude/{rel}\n" for rel in files), encoding="utf-8")
    return shlex.quote(str(path))


def _preview(files: list[str], limit: int) -> list[str]:
    lines = [f"  ! .claude/{rel}" for rel in files[:limit]]
    if len(files) > limit:
        lines.append(f"  …另有 {len(files) - limit} 個")
    return lines


def _commit_commands(message: str) -> list[str]:
    return [
        "    git diff --cached --name-only",
        f"    git commit -qm '{message}'",
    ]


_CHECK_STAGED = (
    "提交會帶走所有已 staged 的內容："
    "先確認 `git diff --cached --name-only` 只列出上述檔再提交。"
)


def stop_mixed_tracking(
    project_root: Path, backup_dir: Path, mixed: MixedTracking, limit: int
) -> InstallRefused:
    """把完整清單寫進 backup_dir，回傳含處置方式的中止例外。"""
    if mixed.ignored_files:
        return _stop_ignored_files(backup_dir, mixed, limit)
    files = mixed.tracked
    quoted = _write_list(backup_dir / "tracked-framework-files.txt", files)
    state = "被 git 忽略" if mixed.version_ignored else "沒有追蹤"
    lines = [
        f"拉取已中止：.claude/VERSION {state}，"
        f"卻仍追蹤下列 {len(files)} 個框架檔。不支援這種混用。",
        "未更新 .claude、未寫入基準點。",
        *_preview(files, limit),
    ]
    to_entries = f"sed 's|^\\.claude/|  - |' {quoted}"
    lines += [
        f"完整清單: {backup_dir / 'tracked-framework-files.txt'}",
        _CHECK_STAGED,
        "處置一，停止追蹤（檔案留在磁碟，之後隨拉取更新）。在專案根目錄執行後重跑：",
        f"    git rm --cached -q --pathspec-from-file={quoted}",
        *_commit_commands("chore: 停止追蹤框架檔"),
    ]
    if (project_root / ".claude" / "sync-preserve.yaml").exists():
        lines += [
            "處置二，保留追蹤，之後拉取都不更新這些檔。把下列命令印出的各行加到 "
            ".claude/sync-preserve.yaml 的 preserve: 底下，提交受追蹤的變更後重跑：",
            f"    {to_entries}",
        ]
    else:
        lines += [
            "處置二，保留追蹤，之後拉取都不更新這些檔。執行後重跑：",
            "    { printf 'preserve:\\n'; "
            f"{to_entries}; }} > .claude/sync-preserve.yaml",
        ]
    if not mixed.version_ignored:
        add_list = backup_dir / "untracked-framework-files.txt"
        add_quoted = _write_list(add_list, mixed.untracked)
        lines += [
            f"磁碟上未追蹤的框架檔共 {len(mixed.untracked)} 個：",
            *_preview(mixed.untracked, limit),
            f"完整清單: {add_list}",
            _CHECK_STAGED,
            "處置三，框架本來就納入版控時，把上面的框架檔補進版控後重跑：",
            f"    git add -f --pathspec-from-file={add_quoted}",
            *_commit_commands("chore: 框架檔納入版控"),
        ]
    return InstallRefused("\n".join(lines))


def _stop_ignored_files(
    backup_dir: Path, mixed: MixedTracking, limit: int
) -> InstallRefused:
    ignored = list(mixed.ignored_files)
    ignored_list = backup_dir / "ignored-framework-files.txt"
    ignored_quoted = _write_list(ignored_list, ignored)
    tracked_list = backup_dir / "tracked-framework-files.txt"
    tracked_quoted = _write_list(tracked_list, mixed.tracked)
    return InstallRefused("\n".join([
        f"拉取已中止：.claude/VERSION 有追蹤，下列 {len(ignored)} 個框架檔卻"
        "被 git 忽略。不支援這種混用。",
        "未更新 .claude、未寫入基準點。",
        *_preview(ignored, limit),
        f"完整清單: {ignored_list}",
        *(
            ["停止追蹤之前，先從 .claude/sync-preserve.yaml 移除 VERSION。"]
            if mixed.version_preserved else []
        ),
        _CHECK_STAGED,
        "處置一，停止追蹤 VERSION 與其他框架檔（檔案留在磁碟，之後隨拉取更新）。"
        "在專案根目錄執行後重跑：",
        f"    git rm --cached -q --pathspec-from-file={tracked_quoted}",
        *_commit_commands("chore: 停止追蹤框架檔"),
        _CHECK_STAGED,
        "處置二，把被忽略的框架檔補進版控後重跑：",
        f"    git add -f --pathspec-from-file={ignored_quoted}",
        *_commit_commands("chore: 框架檔納入版控"),
    ]))


def locked_target(temp_dir: Path, claude_dir: Path) -> str:
    """--install 的目標：sync-base.json 鎖定的 commit；不退回最新版、不看 pin。"""
    sha = read_base_sha(claude_dir)
    if not sha:
        raise InstallRefused(
            "安裝已中止：沒有鎖定版本：.claude/sync-base.json 缺 "
            "last_synced_base_sha。未改動任何檔。"
        )
    if not is_base_reachable(temp_dir, sha):
        raise InstallRefused(
            f"安裝已中止：鎖定的上游 commit {sha[:12]} 不存在。"
            "未改動任何檔，也不改裝最新版。"
        )
    return sha


def _disk_version(claude_dir: Path) -> str | None:
    path = claude_dir / "VERSION"
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8", errors="replace").strip()


def resolve_installed_commit(
    temp_dir: Path, claude_dir: Path, lock_sha: str | None
) -> str | None:
    """磁碟框架對應的上游 commit；沒有 VERSION 回 None，對不到時拒絕。"""
    version = _disk_version(claude_dir)
    if version is None:
        return None
    if lock_sha and is_base_reachable(temp_dir, lock_sha):
        blob = _read_upstream_blob(temp_dir, lock_sha, "VERSION")
        if blob is not None and blob.decode("utf-8", "replace").strip() == version:
            return lock_sha
    tag = version if version.startswith("v") else f"v{version}"
    result = run_git(["rev-list", "-n", "1", f"refs/tags/{tag}"], cwd=str(temp_dir))
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    raise InstallRefused(
        f"安裝已中止：磁碟上的框架版本 {version} 在上游沒有對應的 tag，無法分辨本地修改。"
        "未改動任何檔。處置：把 .claude/VERSION 移到別處後重跑；內容不同的檔會先存到 "
        f".claude/{SYNC_CONFLICTS_DIR}/，再換成上游內容。"
    )


class _Scope:
    """本輪哪些相對 .claude/ 的路徑可以寫或刪。"""

    def __init__(
        self,
        project_root: Path,
        preserve: set[str],
        skills_config: dict | None,
        include_tracked: bool = False,
    ) -> None:
        self.claude_dir = project_root / ".claude"
        self.preserve = preserve
        self.skills_config = skills_config
        self.tracked = set() if include_tracked else _tracked_files(project_root) or set()
        # 大小寫不敏感檔案系統上，只差大小寫的路徑是同一個檔
        self._tracked_folded = {rel.casefold() for rel in self.tracked}

    def is_tracked(self, rel: str) -> bool:
        return rel.casefold() in self._tracked_folded

    def allows(self, rel: str) -> bool:
        path = Path(rel)
        if self.is_tracked(rel) or should_exclude(path):
            return False
        if _is_preserved(rel, self.preserve):
            return False
        return not self.skips_skill(rel)

    def skips_skill(self, rel: str) -> bool:
        """rel 屬於拉取不寫入的 skill（選擇性同步排除或 override）。"""
        path = Path(rel)
        skill = _is_skill_path(path)
        if (
            skill is not None
            and self.skills_config is not None
            and should_exclude_skill(skill, self.skills_config, "pull")
        ):
            return True
        return _is_overridden_skill(self.claude_dir, path)


def _target_files(temp_dir: Path) -> set[str]:
    return {p.as_posix() for p in collect_remote_files(temp_dir)}


def _installed_files(temp_dir: Path, installed_sha: str | None) -> set[str]:
    if installed_sha is None:
        return set()
    files = _list_base_files(temp_dir, installed_sha)
    if files is None:
        raise BaseBlobReadError(installed_sha, "(檔案清單)", b"git ls-tree failed")
    return files


def framework_write_paths(
    project_root: Path, temp_dir: Path, installed_sha: str | None
) -> set[str]:
    """本輪可能寫入或刪除的路徑（供連結檢查）：目標版本與已安裝版本的聯集，去掉追蹤檔。"""
    tracked = {rel.casefold() for rel in _tracked_files(project_root) or ()}
    both = _target_files(temp_dir) | _installed_files(temp_dir, installed_sha)
    return {rel for rel in both if rel.casefold() not in tracked}


def _matches_blob(content: bytes, blob_sha: str) -> bool:
    """content（或其 CRLF 轉 LF 後）的 git blob 雜湊是否等於 blob_sha。"""
    for data in (content, content.replace(b"\r\n", b"\n")):
        if hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == blob_sha:
            return True
    return False


def list_local_changes(
    project_root: Path,
    temp_dir: Path,
    installed_sha: str,
    preserve: set[str],
    skills_config: dict | None,
    include_tracked: bool = False,
) -> list[str]:
    """框架檔中內容與已安裝版本不同者（相對 .claude/，已排序）。

    預設只列未追蹤者；include_tracked=True 時已追蹤的框架檔也列。
    """
    scope = _Scope(project_root, preserve, skills_config, include_tracked)
    changed = []
    for rel, blob in _installed_blobs(temp_dir, installed_sha).items():
        local = scope.claude_dir / rel
        if local.is_symlink() or not local.is_file() or not scope.allows(rel):
            continue
        if not _matches_blob(local.read_bytes(), blob):
            changed.append(rel)
    return sorted(changed)


def tracked_files(project_root: Path) -> set[str]:
    """git 追蹤的 .claude/ 檔；讀不到時拒絕（不可當成「沒有追蹤檔」）。"""
    tracked = _tracked_files(project_root)
    if tracked is None:
        raise InstallRefused("git ls-files 失敗，讀不到追蹤中的檔。")
    return tracked


def upstream_file_list(temp_dir: Path, sha: str) -> set[str]:
    """該版上游清單中屬同步範圍的檔（相對路徑）。"""
    return {r for r in _installed_files(temp_dir, sha) if not should_exclude(Path(r))}


def disk_files(claude_dir: Path) -> list[str]:
    """磁碟上屬同步範圍的檔（相對 .claude/，已排序）；排除目錄不下探。"""
    found = []
    for base, dirs, files in os.walk(claude_dir):
        rel_base = Path(base).relative_to(claude_dir)
        dirs[:] = [d for d in dirs if d != ".git" and not should_exclude(rel_base / d)]
        found += [(rel_base / f).as_posix() for f in files if not should_exclude(rel_base / f)]
    return sorted(found)


def skill_project_files(claude_dir: Path) -> list[str]:
    """skills 內各層 project-integration/ 的磁碟檔（不同步，disk_files 不含）。"""
    found = []
    for base, dirs, files in os.walk(claude_dir / "skills"):
        dirs[:] = [d for d in dirs if d != ".git" and d not in _ARTIFACT_NAMES]
        rel_base = Path(base).relative_to(claude_dir)
        if "project-integration" in rel_base.parts:
            found += [
                (rel_base / f).as_posix()
                for f in files
                if f not in _ARTIFACT_NAMES and not f.endswith(".pyc")
            ]
    return sorted(found)


def ignored_project_files(project_root: Path, rels: list[str]) -> list[str]:
    """rels（相對 .claude/）中會被 git 忽略者，已追蹤的檔一併判定。

    查詢失敗拋 InstallRefused，不可當成沒有命中。
    """
    tracked = tracked_files(project_root)
    queryable = [
        r for r in rels if not _unqueryable(project_root / ".claude", r, tracked)
    ]
    if not queryable:
        return []
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "-z", "--stdin"],
        cwd=project_root,
        input="".join(f".claude/{r}\0" for r in queryable).encode(
            "utf-8", "surrogateescape"
        ),
        capture_output=True,
    )
    if result.returncode not in (0, 1):
        reason = result.stderr.decode("utf-8", "replace").strip()
        raise InstallRefused(f"git check-ignore 結束碼 {result.returncode}：{reason}")
    return sorted(
        p.decode("utf-8", "surrogateescape").removeprefix(".claude/")
        for p in result.stdout.split(b"\0")
        if p
    )


def unpulled_skill_files(
    project_root: Path, preserve: set[str], skills_config: dict | None
) -> set[str]:
    """拉取不寫入的 skill 中已追蹤的檔；停止追蹤它們，其他機器就拿不到。"""
    scope = _Scope(project_root, preserve, skills_config)
    return {rel for rel in tracked_files(project_root) if scope.skips_skill(rel)}


def _installed_blobs(temp_dir: Path, installed_sha: str) -> dict[str, str]:
    """已安裝版本的 {相對路徑: blob 雜湊}。"""
    result = subprocess.run(
        ["git", "ls-tree", "-r", "-z", installed_sha],
        cwd=str(temp_dir),
        capture_output=True,
    )
    if result.returncode != 0:
        raise BaseBlobReadError(installed_sha, "(檔案清單)", result.stderr)
    blobs = {}
    for entry in filter(None, result.stdout.split(b"\0")):
        meta, raw_path = entry.split(b"\t", 1)
        rel = raw_path.decode("utf-8", "surrogateescape")
        blobs[rel] = meta.split()[2].decode("ascii")
    return blobs


def plan_path_swaps(
    project_root: Path,
    temp_dir: Path,
    installed_sha: str | None,
    preserve: set[str],
    skills_config: dict | None,
) -> list[str]:
    """檔案與目錄互換時，寫入前要先刪的舊上游檔（相對 .claude/）。

    擋路者含自建檔或本地修改時拋 InstallRefused。
    """
    scope = _Scope(project_root, preserve, skills_config)
    blobs = _installed_blobs(temp_dir, installed_sha) if installed_sha else {}
    targets = _target_files(temp_dir)
    removals: set[str] = set()
    blockers: set[str] = set()

    def classify(rel: str) -> None:
        local = scope.claude_dir / rel
        untouched = (
            rel in blobs and rel not in targets and scope.allows(rel)
            and not local.is_symlink() and _matches_blob(local.read_bytes(), blobs[rel])
        )
        (removals if untouched else blockers).add(rel)

    for rel in filter(scope.allows, targets):
        for parent in list(Path(rel).parents)[:-1]:
            if (scope.claude_dir / parent).is_file():
                classify(parent.as_posix())
        local = scope.claude_dir / rel
        if local.is_dir() and not local.is_symlink():
            for item in local.rglob("*"):
                if item.is_symlink() or item.is_file():
                    classify(item.relative_to(scope.claude_dir).as_posix())
    if blockers:
        raise InstallRefused("\n".join([
            "拉取已中止：上游把檔案與目錄互換，下列本地內容（自建或改過）擋住新路徑。",
            "未更新 .claude、未寫入基準點。移到別處後重跑。",
            *(f"  ! .claude/{rel}" for rel in sorted(blockers)),
        ]))
    return sorted(removals)


def _remove_for_swaps(scope: _Scope, temp_dir: Path, removals: list[str]) -> None:
    """刪除 removals，並移除新檔位置上只剩空目錄的目錄（含空子目錄）。

    只處理同步範圍內的目標檔，與 plan_path_swaps 一致。
    """
    claude_dir = scope.claude_dir
    for rel in removals:
        (claude_dir / rel).unlink()
    for rel in filter(scope.allows, _target_files(temp_dir)):
        target = claude_dir / rel
        if not target.is_dir() or target.is_symlink():
            continue
        inside = list(target.rglob("*"))
        if all(p.is_dir() and not p.is_symlink() for p in inside):
            # 路徑長者先刪，子目錄才會早於父目錄
            for sub in sorted(inside, key=lambda p: len(p.parts), reverse=True):
                sub.rmdir()
            target.rmdir()


def _is_binary(content: bytes) -> bool:
    if b"\0" in content:
        return True
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _find_markerless_conflicts(
    temp_dir: Path, installed_sha: str, delta: dict[str, str], scope: _Scope
) -> dict[str, str]:
    """合併標記寫不進去的衝突（二進位、只差大小寫的改名）：{上游路徑: 舊路徑}。"""
    renames = _detect_case_only_renames(delta)
    blobs = prefetch_upstream_blobs(temp_dir, installed_sha, delta)
    found = {}
    for new, status in delta.items():
        old = renames.get(new, new)
        if status == "D" or (status == "A" and new not in renames) or new == "VERSION":
            continue
        local = scope.claude_dir / new
        real = _find_case_variant_dirent(local.parent, local.name)
        if real is None or not scope.allows(new):
            continue
        base = _read_upstream_blob(temp_dir, installed_sha, old, blobs=blobs)
        if base is None:
            continue
        current = (local.parent / real).read_bytes()
        upstream = (temp_dir / new).read_bytes()
        if new not in renames and not any(map(_is_binary, (base, current, upstream))):
            continue
        if three_way_merge_file(base, local.parent / real, temp_dir / new)[1]:
            found[new] = old
    return found


def _write(target: Path, content: bytes) -> None:
    """原子寫入；這條路徑不回滾，寫完即刪 _atomic_write 留下的回滾備份。"""
    log: list = []
    _atomic_write(target, content, log)
    for _, backup in log:
        if backup is not None:
            backup.unlink(missing_ok=True)


def _save_copy(claude_dir: Path, rel: str, content: bytes, suffix: str) -> str:
    """存進 .sync-conflicts/<rel>.<suffix>，不覆蓋先前內容不同的副本。

    帶副檔名是為了避開合併衝突副本（同原路徑），以免被下一次衝突覆寫。
    """
    target = _ensure_conflicts_dir(claude_dir) / f"{rel}.{suffix}"
    candidate, number = target, 0
    while candidate.exists() and candidate.read_bytes() != content:
        number += 1
        candidate = target.with_name(f"{target.name}.{number}")
    _write(candidate, content)
    return candidate.relative_to(claude_dir).as_posix()


def _write_new_file(
    claude_dir: Path, temp_dir: Path, rel: str, installed: set[str], pc_index: dict
) -> int | None:
    """處理磁碟缺檔與「已安裝版本沒有」的檔；傳回寫入數，None 表示交給三方合併。"""
    local = claude_dir / rel
    if local.exists() and rel in installed:
        return None
    content = (temp_dir / rel).read_bytes()
    if local.exists():
        current = local.read_bytes()
        if current.replace(b"\r\n", b"\n") == content.replace(b"\r\n", b"\n"):
            return 0
        saved = _save_copy(claude_dir, rel, current, "local")
        print_color(f"   本地同路徑檔內容不同，原內容已存 .claude/{saved}: {rel}", "yellow")
    else:
        new_rel, new_content, action = resolve_pc_collision(rel, content, pc_index)
        if action == "dedup_skip":
            return 0
        if action == "renumber":
            print_color(f"   PC 撞號自動重編: {rel} → {new_rel}", "yellow")
            return _apply_renumbered_pc(claude_dir, new_rel, new_content, pc_index, [])
    _write(local, content)
    return 1


def _write_in_order(
    project_root: Path,
    temp_dir: Path,
    installed_sha: str | None,
    scope: _Scope,
    preserve: set[str],
    skills_config: dict | None,
) -> tuple[int, list[str], list[str], dict[str, str]]:
    """寫入順序：其他檔、settings.json、VERSION。"""
    claude_dir = scope.claude_dir
    installed = _installed_files(temp_dir, installed_sha)
    delta = compute_upstream_delta(temp_dir, installed_sha) if installed_sha else {}
    removals = plan_path_swaps(
        project_root, temp_dir, installed_sha, preserve, skills_config
    )
    _remove_for_swaps(scope, temp_dir, removals)
    markerless = (
        _find_markerless_conflicts(temp_dir, installed_sha, delta, scope)
        if installed_sha else {}
    )
    saved = {
        new: _save_copy(claude_dir, new, (temp_dir / new).read_bytes(), "upstream")
        for new in markerless
    }
    # 純大小寫改名由三方合併成對處理
    renamed = set(_detect_case_only_renames(delta))
    candidates = sorted(
        (r for r in _target_files(temp_dir) - renamed - {"VERSION"} if scope.allows(r)),
        key=lambda r: (write_order(r), r),
    )
    pc_index = build_local_pc_index(claude_dir)
    handled: set[str] = set()
    applied = len(removals)

    def write_group(order: int) -> None:
        nonlocal applied
        for rel in candidates:
            if write_order(rel) != order:
                continue
            count = _write_new_file(claude_dir, temp_dir, rel, installed, pc_index)
            if count is not None:
                handled.add(rel)
                applied += count

    write_group(0)
    conflicts: list[str] = []
    residue: list[str] = []
    if installed_sha:
        skipped = {rel for rel in delta if scope.is_tracked(rel)}
        # 上游把檔案改成目錄：舊檔的刪除不交給三方合併（該處可能已是目錄或已不在）
        new_dirs = {
            p.as_posix() for t in _target_files(temp_dir) for p in Path(t).parents
        }
        skipped |= {r for r, s in delta.items() if s == "D" and r in new_dirs}
        merged, conflicts, residue = apply_upstream_delta(
            project_root, temp_dir, installed_sha, preserve, skills_config,
            skip_paths=skipped | handled | set(removals) | {"VERSION"}
            | set(markerless) | set(markerless.values()),
        )
        applied += merged
    write_group(write_order("settings.json"))
    if scope.allows("VERSION") and (temp_dir / "VERSION").is_file():
        content = (temp_dir / "VERSION").read_bytes()
        local = claude_dir / "VERSION"
        if not local.exists() or local.read_bytes() != content:
            _write(local, content)
            applied += 1
    return applied, conflicts, residue, saved


def apply_framework_version(
    project_root: Path,
    temp_dir: Path,
    target_sha: str,
    lock_sha: str | None,
    preserve: set[str],
    skills_config: dict | None,
) -> tuple[int, list[str], list[str], dict[str, str]]:
    """把目標版本寫進未納入版控的 .claude/；不在兩版清單內的檔不動。

    傳回 (寫入或刪除數, 有標記的衝突檔, 上游已刪而本地改過故保留的檔,
    沒有標記的衝突 {檔: 上游副本路徑})。
    例外：FrameworkWriteFailed（寫檔 OSError）、InstallRefused、BaseBlobReadError。
    """
    claude_dir = project_root / ".claude"
    old_version = _disk_version(claude_dir) or "無"
    installed_sha = resolve_installed_commit(temp_dir, claude_dir, lock_sha)
    print_color(f"   目標 {target_sha[:12]}，已安裝 {(installed_sha or '無')[:12]}", "green")
    scope = _Scope(project_root, preserve, skills_config)
    try:
        return _write_in_order(
            project_root, temp_dir, installed_sha, scope, preserve, skills_config
        )
    except OSError as exc:
        path = str(exc.filename or claude_dir)
        path = path.removeprefix(f"{project_root}/")
        raise FrameworkWriteFailed(path, exc.strerror or str(exc), old_version) from exc

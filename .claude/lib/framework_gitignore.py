"""由上游某版檔案清單產生 .claude/.gitignore 與 .worktreeinclude 的框架區塊。

純函式：不執行 git、不連網、不讀寫檔案。路徑一律是相對 .claude/ 的 posix 字串。
"""

import re
from pathlib import Path
from typing import Iterable

from lib.framework_untrack import HEADER_PREFIX
from lib.sync_exclude_manifest import (
    NESTED_LOCAL_ONLY_DIR_NAMES,
    NESTED_LOCAL_ONLY_NAMES,
    is_preserved,
    should_exclude_on_pull,
)
from lib.sync_pull_install import PROJECT_TRACKABLE_DIRS

BEGIN_MARKER = "# >>> claude-framework（由 sync-pull 產生，不要手改） >>>"
END_MARKER = "# <<< claude-framework <<<"
_ESCAPED = re.compile(r"([\\*?\[ ])")


def _escape(path: str) -> str:
    return _ESCAPED.sub(r"\\\1", path)


def _in_sync_scope(files: Iterable[str]) -> list[str]:
    return [f for f in files if not should_exclude_on_pull(Path(f))]


def _entry_of(rel: str) -> str:
    """檔案所屬條目；目錄條目以 / 結尾。"""
    parts = rel.split("/")
    depth = 2 if parts[0].lower() in PROJECT_TRACKABLE_DIRS else 1
    if len(parts) <= depth:
        return rel
    return "/".join(parts[:depth]) + "/"


def framework_entries(
    upstream_files: Iterable[str], own_tracked: Iterable[str]
) -> list[str]:
    """上游清單的忽略條目；含專案追蹤檔的 skill、agent、command 不列。

    不同步的檔（例如 project-integration/）不算：該檔由 kept_files 開例外，
    所屬 skill 的其餘檔仍停止追蹤、隨拉取更新。
    """
    owned = {
        _entry_of(f).casefold()
        for f in _in_sync_scope(own_tracked)
        if f.split("/", 1)[0].lower() in PROJECT_TRACKABLE_DIRS
    }
    entries = {_entry_of(f) for f in _in_sync_scope(upstream_files)}
    return sorted(e for e in entries if e.casefold() not in owned)


def kept_files(
    preserve: set[str],
    tracked: Iterable[str],
    upstream_files: Iterable[str],
    local_files: Iterable[str],
) -> set[str]:
    """必須保持追蹤的檔：已追蹤而不在上游清單者，加上 sync-preserve 命中的本地檔。"""
    upstream = {f.casefold() for f in _in_sync_scope(upstream_files)}
    own = {f for f in tracked if f.casefold() not in upstream}
    return own | {f for f in local_files if is_preserved(f, preserve)}


def _open_directory(directory: str, keep: list[str]) -> list[str]:
    """忽略 directory（以 / 結尾）底下內容，逐層開放 keep 中的檔。"""
    lines = [f"/{_escape(directory)}*"]
    children = sorted({k[len(directory):].split("/", 1)[0] for k in keep})
    for child in children:
        path = directory + child
        below = [k for k in keep if k[len(directory):].startswith(child + "/")]
        if below:
            lines.append(f"!/{_escape(path)}/")
            lines += _open_directory(path + "/", [path + k[len(path):] for k in below])
        else:
            lines.append(f"!/{_escape(path)}")
    return lines


def ignore_lines(version: str, entries: Iterable[str], keep: set[str]) -> list[str]:
    """.claude/.gitignore 的全部行。"""
    lines = [f"{HEADER_PREFIX}{version}（由 sync-pull 產生，不要手改）"]
    kept_folded = {k.casefold() for k in keep}
    for entry in sorted(entries):
        if not entry.endswith("/"):
            if entry.casefold() not in kept_folded:
                lines.append(f"/{_escape(entry)}")
            continue
        inside = sorted(
            entry + k[len(entry):]
            for k in keep
            if k.casefold().startswith(entry.casefold())
        )
        lines += _open_directory(entry, inside) if inside else [f"/{_escape(entry)}"]
    return lines


def has_header(ignore_text: str) -> bool:
    return ignore_text.startswith(HEADER_PREFIX)


def _block_span(lines: list[str]) -> tuple[int, int] | None:
    """標記區塊的 [起, 迄] 行索引；沒有回 None，不成對拋 ValueError。"""
    begins = [i for i, line in enumerate(lines) if line.strip() == BEGIN_MARKER]
    ends = [i for i, line in enumerate(lines) if line.strip() == END_MARKER]
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or begins[0] > ends[0]:
        raise ValueError(".worktreeinclude 的 claude-framework 標記不成對")
    return begins[0], ends[0]


def has_block(worktreeinclude: str) -> bool:
    return _block_span(worktreeinclude.splitlines()) is not None


def _local_name_exclusions() -> list[str]:
    """排除框架目錄底下各層的本機產物。

    被整個匹配的目錄無法再以 ! 排除子項，所以目錄條目寫成 /**，再取消目錄匹配。
    """
    files = NESTED_LOCAL_ONLY_NAMES - NESTED_LOCAL_ONLY_DIR_NAMES
    return [
        "!/.claude/**/",
        *(f"!/.claude/**/{name}/**" for name in sorted(NESTED_LOCAL_ONLY_DIR_NAMES)),
        *(f"!/.claude/**/{name}" for name in sorted(files)),
    ]


def worktreeinclude_text(existing: str, entries: Iterable[str]) -> str:
    """把 entries 寫進檔案開頭的標記區塊；其餘行依原順序接在後面。

    區塊固定在開頭：`!/.claude/**/` 會取消排在它前面的目錄規則。
    """
    lines = existing.splitlines(keepends=True)
    span = _block_span(lines)
    if span is not None:
        lines = lines[: span[0]] + lines[span[1] + 1 :]
    block = [
        BEGIN_MARKER,
        *(
            f"/.claude/{_escape(e)}{'**' if e.endswith('/') else ''}"
            for e in sorted(entries)
        ),
        *_local_name_exclusions(),
        END_MARKER,
    ]
    return "".join(f"{line}\n" for line in block) + "".join(lines)


def lists_skill(ignore_text: str, name: str) -> bool:
    """忽略清單是否有該 skill 的整目錄條目（含開了例外的逐層寫法）。"""
    directory = f"/skills/{_escape(name)}/"
    return bool({directory, f"{directory}*"} & set(ignore_text.splitlines()))


def drop_skill(text: str, name: str) -> str:
    """移除屬該 skill 的行。

    有標記區塊（.worktreeinclude）時只動區塊內；區塊外是使用者的行。
    沒有區塊的是工具獨占的忽略清單。
    """
    directory = f"/skills/{_escape(name)}/"
    lines = text.splitlines(keepends=True)
    span = _block_span(lines)
    if span is None:
        first, last, prefixes = 0, len(lines), (directory, f"!{directory}")
    else:
        (first, last), prefixes = span, (f"/.claude{directory}",)
    return "".join(
        line
        for index, line in enumerate(lines)
        if not (first <= index <= last and line.startswith(prefixes))
    )

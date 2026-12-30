"""ticket track brief：只印接手需要的票面內容（唯讀，不寫票面）。

略過模板註解、查重清單與 Commit 規範；過長的段截斷並印出讀全文的命令。
需要全文時用 `ticket track full`。
"""

from __future__ import annotations

import argparse
import re
from typing import Any, Dict, List, Optional, Tuple

from ticket_system.lib.managed_subsections import (
    CLI_MANAGED_H3_HEADINGS,
    CREATE_GENERATED_H3_HEADINGS,
    DISPATCH_LOG_SECTION,
)
from ticket_system.lib.section_locator import fenced_line_flags, mask_fenced_lines
from ticket_system.lib.ticket_ops import load_and_validate_ticket

from .track_query import _check_yaml_error

BLOCK_CHAR_LIMIT = 1500
CONTEXT_BUNDLE_SECTION = "Context Bundle"
TASK_SUMMARY_SECTION = "Task Summary"
NEEDS_CONTEXT_SECTION = "NeedsContext"
PREFACE_TITLE = "前言"  # 第一個 H3 之前的內容；只在同章節另有 H3 時標示
SKIPPED_H3 = (*CLI_MANAGED_H3_HEADINGS, *CREATE_GENERATED_H3_HEADINGS)

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_H2_HEADING = re.compile(r"^## +(.+?)[ \t]*$", re.MULTILINE)
_H3_HEADING = re.compile(r"^### +(.+?)[ \t]*$", re.MULTILINE)
_FENCE_MARKER = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_TRAILING_SEPARATOR = re.compile(r"\n*^---[ \t]*\Z", re.MULTILINE)


def _strip_comments(text: str) -> str:
    """移除 code 之外的 HTML 註解。

    在遮罩後的等長副本上比對、在原文上刪除：fence 內的註解原樣保留，
    而註解本身含有的 fence 會隨註解整段移除。行內程式碼也遮罩，
    否則內文引述的 `<!--` 會與後面的 `-->` 配對而吞掉中間內容。
    """
    masked = _INLINE_CODE.sub(lambda m: " " * len(m.group()), mask_fenced_lines(text))
    kept = []
    position = 0
    for match in _HTML_COMMENT.finditer(masked):
        kept.append(text[position:match.start()])
        position = match.end()
    kept.append(text[position:])
    return "".join(kept)


def _collapse_blank_lines(text: str) -> str:
    """移除 fence 外的連續空行。"""
    lines = text.split("\n")
    result: List[str] = []
    for line, fenced in zip(lines, fenced_line_flags(lines)):
        if not fenced and not line.strip() and (not result or not result[-1].strip()):
            continue
        result.append(line)
    return "\n".join(result).strip("\n")


def _split_by_heading(content: str, heading: re.Pattern) -> List[Tuple[str, str]]:
    """依 fence 外的標題切成（標題, 內文）；首個標題之前的內容標題為空字串。"""
    matches = list(heading.finditer(mask_fenced_lines(content)))
    starts = [0] + [m.end() for m in matches]
    ends = [m.start() for m in matches] + [len(content)]
    titles = [""] + [content[m.start(1):m.end(1)] for m in matches]
    return [(title, content[start:end]) for title, start, end in zip(titles, starts, ends)]


def _sections(body: str) -> List[Tuple[str, str]]:
    """依票面順序回傳（H2 章節名, 去雜訊內容）；先去註解再切，註解內的 H2 字面不成為章節。"""
    result = []
    for name, content in _split_by_heading(_strip_comments(body), _H2_HEADING)[1:]:
        cleaned = _TRAILING_SEPARATOR.sub("", _collapse_blank_lines(content))
        result.append((name, cleaned.strip("\n")))
    return result


def _h3_blocks(content: str) -> List[Tuple[str, str]]:
    blocks = _split_by_heading(content, _H3_HEADING)
    return [(title, text.strip("\n")) for title, text in blocks if text.strip()]


def _labelled_blocks(content: str) -> List[Tuple[str, str]]:
    """同 _h3_blocks；另有 H3 時，第一個 H3 之前的段以 PREFACE_TITLE 為標題。"""
    blocks = _h3_blocks(content)
    if len(blocks) > 1 and not blocks[0][0]:
        blocks[0] = (PREFACE_TITLE, blocks[0][1])
    return blocks


def _excerpt_blocks(name: str, content: str) -> List[Tuple[str, str]]:
    """要印出的段（不含 CLI／create 產生者）：NeedsContext 全部，其餘取前言與最後一段。"""
    blocks = [b for b in _labelled_blocks(content) if b[0] not in SKIPPED_H3]
    if name == NEEDS_CONTEXT_SECTION:
        return blocks
    return [b for index, b in enumerate(blocks) if b[0] == PREFACE_TITLE or index == len(blocks) - 1]


def _last_dispatch_entry(content: str) -> Optional[str]:
    """〈派發日誌〉的最後一筆；不截斷（派發時寫入的約束只在這裡）。"""
    entries = [
        line
        for title, text in _h3_blocks(content)
        if title == DISPATCH_LOG_SECTION
        for line in text.split("\n")
        if line.startswith("- [")
    ]
    return entries[-1] if entries else None


def _open_fence_marker(lines: List[str], kept: int) -> str:
    """lines[:kept] 截斷後未關閉的 fence 的關閉字元；沒有則空字串。

    未關閉的 fence 不被 fenced_line_flags 認定，故全文判為 fence 內、前段單獨判定卻不是的
    第一行，就是被截斷的 fence 的開頭行。
    """
    whole = fenced_line_flags(lines)
    prefix = fenced_line_flags(lines[:kept])
    for index in range(kept):
        if whole[index] and not prefix[index]:
            return _FENCE_MARKER.match(lines[index]).group(1)
    return ""


def _truncate(text: str, ticket_id: str, section: str) -> str:
    """超過上限時在行邊界截斷（至少留一行），補上被截斷的 fence 的關閉行，並印出讀全文的命令。"""
    if len(text) <= BLOCK_CHAR_LIMIT:
        return text
    lines = text.split("\n")
    kept = 1
    size = len(lines[0])
    while kept < len(lines) and size + 1 + len(lines[kept]) <= BLOCK_CHAR_LIMIT:
        size += 1 + len(lines[kept])
        kept += 1
    remaining = len(lines) - kept
    if not remaining:
        return text
    notice = (
        f"[已截斷] 本段另有 {remaining} 行；"
        f'讀全文：ticket track log {ticket_id} --section "{section}"'
    )
    marker = _open_fence_marker(lines, kept)
    return "\n".join([*lines[:kept], *([marker] if marker else []), notice])


def _line_count(text: str) -> int:
    return len(text.split("\n"))


def _toc(sections: List[Tuple[str, str]]) -> str:
    entries: List[str] = []
    empty: List[str] = []
    for name, content in sections:
        if not content:
            empty.append(name)
            continue
        entries.append(f"- {name}（{_line_count(content)} 行）")
        entries.extend(
            f"  - {title}（{_line_count(text)} 行）"
            for title, text in _labelled_blocks(content)
            if title
        )
    if empty:
        entries.append(f"- 無內容：{'、'.join(empty)}")
    return "\n".join(entries)


def _section_excerpts(sections: List[Tuple[str, str]], ticket_id: str) -> List[str]:
    """各章節要印出的段落：Context Bundle 整段，其餘依 _excerpt_blocks，另加派發日誌最後一筆。"""
    excerpts: List[str] = []
    for name, content in sections:
        if name == TASK_SUMMARY_SECTION or not content:
            continue
        if name == CONTEXT_BUNDLE_SECTION:
            excerpts.append(f"### {name}\n{_truncate(content, ticket_id, name)}")
            continue
        for title, text in _excerpt_blocks(name, content):
            label = f"### {name}〈{title}〉" if title else f"### {name}"
            excerpts.append(f"{label}\n{_truncate(text, ticket_id, name)}")
        entry = _last_dispatch_entry(content)
        if entry:
            excerpts.append(f"### {name}〈{DISPATCH_LOG_SECTION}〉最後一筆\n{entry}")
    return excerpts


def _field(ticket: Dict[str, Any], key: str, subkey: str) -> Any:
    value = ticket.get(key)
    return value.get(subkey) if isinstance(value, dict) else None


def _as_list(value: Any) -> List[Any]:
    if not value:
        return []
    return value if isinstance(value, list) else [value]


def _unchecked_acceptance(ticket: Dict[str, Any]) -> str:
    items = [str(item) for item in _as_list(ticket.get("acceptance"))]
    unchecked = [
        f"{index}. [ ] {item.removeprefix('[ ]').strip()}"
        for index, item in enumerate(items, start=1)
        if not item.startswith("[x]")
    ]
    heading = f"## 未勾選的驗收（{len(unchecked)}／{len(items)}）"
    return "\n".join([heading, *unchecked])


def render_brief(ticket: Dict[str, Any]) -> str:
    """組出接手摘要文字。"""
    ticket_id = ticket.get("id", "")
    blocked_by = "、".join(str(i) for i in _as_list(ticket.get("blockedBy"))) or "無"
    sections = _sections(ticket.get("_body", ""))
    files = "\n".join(f"- {path}" for path in _as_list(_field(ticket, "where", "files")))
    header = (
        f"# {ticket_id} {ticket.get('title', '')}\n"
        f"{ticket.get('type', '')}｜{ticket.get('status', '')}｜"
        f"{ticket.get('priority', '')}｜blockedBy：{blocked_by}"
    )
    parts = [
        header,
        f"## what\n{ticket.get('what') or ''}",
        f"## how.strategy\n{_field(ticket, 'how', 'strategy') or ''}",
        f"## where.files\n{files}",
        _unchecked_acceptance(ticket),
        "\n\n".join(["## 各章節最後一段", *_section_excerpts(sections, ticket_id)]),
        f"## 章節目錄（全文：ticket track full {ticket_id}）\n{_toc(sections)}",
    ]
    return "\n\n".join(parts)


def execute_brief(args: argparse.Namespace, version: str) -> int:
    """印出接手摘要；票不存在或 YAML 錯誤回傳 1。"""
    ticket, error = load_and_validate_ticket(version, args.ticket_id)
    if error:
        return 1
    if _check_yaml_error(ticket, args.ticket_id):
        return 1
    print(render_brief(ticket))
    return 0


def register_brief(subparsers: argparse._SubParsersAction) -> None:
    """註冊 `track brief` 子命令。"""
    parser = subparsers.add_parser("brief", help="只印接手需要的票面內容（全文用 full）")
    parser.add_argument("ticket_id", help="Ticket ID")
    parser.add_argument("--version", help="版本號")

"""派發改寫的共用判斷：改寫 hook 與長度守衛讀同一份結果。

兩支 hook 在同一次 PreToolUse:Agent 各自執行；改寫 hook 接手的派發，長度守衛
必須讓位，故接手條件只在本模組定義一次。
"""

from __future__ import annotations

import importlib.util
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import List, Optional

from .hook_ticket import find_ticket_file
from .ticket_id_pattern import extract_ticket_id_anchored

_TARGET_LINE = re.compile(r"^Ticket[:：]\s*`?(?P<id>[\w.\-]+)`?$")
_STATUS_LINE = re.compile(r"^status:[ \t]*['\"]?(\w+)", re.MULTILINE)
_CLAIM_TOKEN = "ticket track claim"
_CLAIM_PREFIX = "認領"
_TASK_HEADING = "## 任務"
_CLOSING_PREFIX = "收尾："
_COMPLETE_TOKEN = "ticket track complete"
# 手寫行含任一否定詞即不算認領行；誤判只會不接手（原文照送），故寧可從嚴
# 英文以小寫、直引號列出；比對前整行轉小寫並把彎引號換成直引號
_NEGATIONS = (
    "不要", "不得", "不可", "不需", "不用", "不應", "不准", "無須", "勿", "禁止", "別",
    "do not", "don't",
)
STATUS_PENDING = "pending"


@dataclass
class DispatchPrompt:
    """接手範圍內的派發 prompt 解析結果。"""

    ticket_id: str
    task_summary: Optional[str] = None
    individual: List[str] = field(default_factory=list)
    complete_skeleton: bool = False
    commit_policy: str = "agent"
    closing_complete: bool = False
    line_count: int = 0


def _load_skeleton_module() -> ModuleType:
    """依檔案路徑載入骨架模組（與 CLI、基線量測同一份，不需安裝 ticket 套件）。"""
    path = (
        Path(__file__).resolve().parents[1]
        / "skills" / "ticket" / "ticket_system" / "lib" / "dispatch_skeleton.py"
    )
    spec = importlib.util.spec_from_file_location("_dispatch_skeleton_shared", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _target_ticket_id(first_line: str) -> Optional[str]:
    """首行整行為「Ticket: <票號>」時回傳票號。"""
    if not _TARGET_LINE.match(first_line):
        return None
    return extract_ticket_id_anchored(first_line)


def _commit_policy_of(line: str, current: str) -> str:
    if line.startswith("Commit policy: PM "):
        return "pm"
    if line.startswith("Commit policy: none"):
        return "none"
    return current


def _is_handwritten_claim(line: str, ticket_id: str) -> bool:
    """手寫行是否為本票的認領指示：命令帶完整的本票票號，且整行沒有否定詞。

    只提到命令、帶別張票或否定句多半是審查與唯讀派發，換成骨架會要求代理人
    認領並實作。
    """
    normalized = line.lower().replace("\u2019", "'")
    if any(word in normalized for word in _NEGATIONS):
        return False
    # 票號後不可再接票號字元（005 不可對上 0051 或 005.1）
    pattern = (
        re.escape(_CLAIM_TOKEN) + r"\s+`?" + re.escape(ticket_id)
        + r"(?![A-Za-z0-9_\-]|\.[A-Za-z0-9])"
    )
    return re.search(pattern, line) is not None


def parse_dispatch_prompt(prompt: str) -> Optional[DispatchPrompt]:
    """接手範圍內回傳解析結果，否則 None。

    範圍：首行整行為「Ticket: <票號>」，且含認領行，或扣掉骨架行後沒有其他內容。
    完整骨架（有認領與收尾行、沒有個別行）即使填了任務摘要也原樣送出。
    """
    lines = (prompt or "").strip().splitlines()
    if not lines:
        return None
    ticket_id = _target_ticket_id(lines[0].strip())
    if not ticket_id:
        return None
    is_skeleton = _load_skeleton_module().is_skeleton_line
    result = DispatchPrompt(ticket_id=ticket_id, line_count=len(lines))
    has_claim = has_closing = after_heading = False
    for raw in lines[1:]:
        line = raw.strip()
        if not line:
            continue
        result.commit_policy = _commit_policy_of(line, result.commit_policy)
        if line.startswith(_CLOSING_PREFIX) and _COMPLETE_TOKEN in line:
            result.closing_complete = True
        if is_skeleton(line):
            has_claim = has_claim or (
                _CLAIM_TOKEN in line and line.startswith(_CLAIM_PREFIX)
            )
            has_closing = has_closing or line.startswith(_CLOSING_PREFIX)
            after_heading = line == _TASK_HEADING
            continue
        has_claim = has_claim or _is_handwritten_claim(line, ticket_id)
        if after_heading and result.task_summary is None:
            result.task_summary = line
        else:
            result.individual.append(line)
        after_heading = False
    if not has_claim and (result.individual or result.task_summary):
        return None
    result.complete_skeleton = has_claim and has_closing and not result.individual
    return result


def ticket_status(ticket_id: str) -> Optional[str]:
    """票面 frontmatter 的 status；找不到票回傳 None。"""
    path = find_ticket_file(ticket_id)
    if path is None:
        return None
    match = _STATUS_LINE.search(path.read_text(encoding="utf-8"))
    return match.group(1) if match else None


def takeover(tool_input: dict) -> Optional[DispatchPrompt]:
    """改寫 hook 會接手時回傳解析結果；長度守衛據此讓位。

    只接手 pending 票：同一張 in_progress 票常同時派給多個代理人，改寫會讓
    後寫入的約束蓋過前一個代理人要讀的派發日誌最後一筆。
    """
    parsed = parse_dispatch_prompt(tool_input.get("prompt") or "")
    if parsed is None or parsed.complete_skeleton:
        return None
    if not (tool_input.get("subagent_type") or "").strip():
        return None
    if ticket_status(parsed.ticket_id) != STATUS_PENDING:
        return None
    return parsed


def lines_to_preserve(prompt: str, regenerated: Optional[str]) -> List[str]:
    """改寫後會消失的原文行，依原順序。

    regenerated 是同一組參數重新產生的骨架；None 表示產生失敗，整份原文都要保留。
    比對不經 is_skeleton_line：它的佔位接受任意命令、票號與代理人名。
    派發日誌指引隨 --note 有無出現，比對前去掉。未填寫的任務摘要佔位行
    沒有內容，兩種情況都不保留。
    """
    skeleton = _load_skeleton_module()
    lines = [
        ln.strip() for ln in (prompt or "").splitlines()
        if ln.strip() and ln.strip() != skeleton.DEFAULT_TASK_SUMMARY
    ]
    if regenerated is None:
        return lines
    hint = skeleton.DISPATCH_NOTE_HINT
    known = {ln.strip().replace(hint, "") for ln in regenerated.splitlines()}
    return [ln for ln in lines if ln.replace(hint, "") not in known]

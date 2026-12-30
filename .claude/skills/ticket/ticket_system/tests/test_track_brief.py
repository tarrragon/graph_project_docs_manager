"""ticket track brief：只印接手需要的票面內容。"""

import re
from argparse import Namespace
from unittest.mock import patch

import pytest

from ticket_system.commands import track
from ticket_system.commands.track_brief import (
    BLOCK_CHAR_LIMIT,
    execute_brief,
    render_brief,
)

TICKET_ID = "0.31.0-W4-001"
LONG_STRATEGY = "策略行 " * 600


def _ticket(body: str = "", **overrides):
    ticket = {
        "id": TICKET_ID,
        "title": "測試票",
        "type": "IMP",
        "status": "pending",
        "priority": "P1",
        "blockedBy": ["0.31.0-W4-002", "0.31.0-W4-003"],
        "what": "做一件事",
        "how": {"strategy": LONG_STRATEGY},
        "where": {"files": ["a/b.py::read", "c/d.py::write"]},
        "acceptance": ["[x] 已完成條件", "[ ] 未完成甲", "[x] 已完成乙", "[ ] " + "長" * 2000],
        "_body": body,
    }
    ticket.update(overrides)
    return ticket


BODY = """# Execution Log

## Task Summary

摘要內容

---

## Problem Analysis
<!-- 模板註解不可出現 -->

### 較早的段

較早段內文

### 較後的段

保留段內文
<!-- 段內註解不可出現 -->

```markdown
<!-- fence 內註解要保留 -->
## fence 內的假章節
```

### 查重紀錄

查重內文

### 派發日誌

- [2026-01-01] 第一筆派發
- [2026-01-02] 最後一筆派發

### Commit 規範

Commit 規範內文

---

## Solution
<!-- 選填 -->

---

## Context Bundle

### Task Reference
參照內文

### Rationale Chain
理由內文
"""


def _numbered(count: int) -> str:
    return "\n".join(f"第 {i:03d} 行的內容填充文字" for i in range(1, count + 1))


def test_unchecked_acceptance_keeps_original_numbers():
    out = render_brief(_ticket())

    assert "## 未勾選的驗收（2／4）" in out
    assert "2. [ ] 未完成甲" in out
    assert "4. [ ] " + "長" * 2000 in out
    assert "已完成條件" not in out
    assert "已完成乙" not in out


def test_header_where_and_strategy_are_complete():
    out = render_brief(_ticket())

    assert out.startswith(f"# {TICKET_ID} 測試票\n")
    assert "IMP｜pending｜P1｜blockedBy：0.31.0-W4-002、0.31.0-W4-003" in out
    assert "a/b.py::read" in out
    assert "c/d.py::write" in out
    assert LONG_STRATEGY.strip() in out
    assert "[已截斷]" not in out


def test_empty_blocked_by_prints_none():
    assert "blockedBy：無" in render_brief(_ticket(blockedBy=[]))


def test_last_block_kept_and_noise_dropped():
    out = render_brief(_ticket(BODY))
    last_blocks = out.split("## 各章節最後一段")[1].split("## 章節目錄")[0]

    assert "### Problem Analysis〈較後的段〉" in last_blocks
    assert "保留段內文" in last_blocks
    assert "<!-- fence 內註解要保留 -->" in last_blocks
    for absent in ("較早段內文", "查重內文", "Commit 規範內文", "模板註解不可出現",
                   "段內註解不可出現", "摘要內容", "第一筆派發"):
        assert absent not in out


def test_dispatch_log_prints_only_last_entry():
    out = render_brief(_ticket(BODY))

    assert "### Problem Analysis〈派發日誌〉最後一筆\n- [2026-01-02] 最後一筆派發" in out
    assert "第一筆派發" not in out


def test_context_bundle_prints_every_subsection():
    out = render_brief(_ticket(BODY))

    assert "參照內文" in out
    assert "理由內文" in out


def test_toc_lists_blocks_and_empty_sections_but_not_fenced_headings():
    toc = render_brief(_ticket(BODY)).split(f"## 章節目錄（全文：ticket track full {TICKET_ID}）")[1]

    assert re.search(r"^- Problem Analysis（\d+ 行）$", toc, re.MULTILINE)
    assert re.search(r"^  - 較早的段（\d+ 行）$", toc, re.MULTILINE)
    assert "- 無內容：Solution" in toc
    assert "fence 內的假章節" not in toc


def test_inline_code_comment_marker_does_not_swallow_content():
    body = "## Solution\n\n比對 `<!--` 開頭\n中段內容\n<!-- 註解 -->\n尾段內容\n"

    out = render_brief(_ticket(body))

    assert "中段內容" in out
    assert "尾段內容" in out
    assert "<!-- 註解 -->" not in out


def test_blank_lines_collapse_outside_fence_only():
    body = "## Solution\n\n甲\n\n\n\n乙\n\n```text\n丙\n\n\n丁\n```\n"

    out = render_brief(_ticket(body))

    assert "甲\n\n乙" in out
    assert "丙\n\n\n丁" in out


def test_short_block_is_not_truncated():
    out = render_brief(_ticket("## Solution\n\n" + _numbered(10)))

    assert "第 010 行" in out
    assert "[已截斷]" not in out


def test_long_block_is_truncated_at_line_boundary():
    total = 200
    out = render_brief(_ticket("## Solution\n\n" + _numbered(total)))

    printed = re.findall(r"^第 \d{3} 行的內容填充文字$", out, re.MULTILINE)
    assert 0 < len(printed) < total
    assert len("\n".join(printed)) <= BLOCK_CHAR_LIMIT
    assert (
        f"[已截斷] 本段另有 {total - len(printed)} 行；"
        f'讀全文：ticket track log {TICKET_ID} --section "Solution"'
    ) in out


def test_long_context_bundle_is_truncated():
    out = render_brief(_ticket("## Context Bundle\n\n" + _numbered(200)))

    assert f'ticket track log {TICKET_ID} --section "Context Bundle"' in out


def test_missing_ticket_returns_1():
    args = Namespace(ticket_id="0.31.0-W4-999", version=None)
    with patch("ticket_system.lib.ticket_ops.load_ticket", return_value=None):
        assert execute_brief(args, "0.31.0") == 1


def test_yaml_error_returns_1():
    args = Namespace(ticket_id=TICKET_ID, version=None)
    broken = {"id": TICKET_ID, "_yaml_error": "bad"}
    with patch("ticket_system.lib.ticket_ops.load_ticket", return_value=broken):
        assert execute_brief(args, "0.31.0") == 1


def test_existing_ticket_prints_and_returns_0(capsys):
    args = Namespace(ticket_id=TICKET_ID, version=None)
    with patch("ticket_system.lib.ticket_ops.load_ticket", return_value=_ticket(BODY)):
        assert execute_brief(args, "0.31.0") == 0
    assert "## what" in capsys.readouterr().out


def test_command_table_routes_brief():
    assert track._create_command_handlers()["brief"] is execute_brief


def _last_blocks(out: str) -> str:
    return out.split("## 各章節最後一段")[1].split("## 章節目錄")[0]


def test_preface_is_listed_and_printed_with_last_block():
    body = "## Solution\n\n前言內文\n\n### 中段\n\n中段內文\n\n### 末段\n\n末段內文\n"

    out = render_brief(_ticket(body))

    assert re.search(r"^  - 前言（1 行）$", out, re.MULTILINE)
    assert "### Solution〈前言〉\n前言內文" in _last_blocks(out)
    assert "末段內文" in _last_blocks(out)
    assert "中段內文" not in out


def test_section_without_h3_is_not_labelled_preface():
    out = render_brief(_ticket("## Solution\n\n只有前言\n"))

    assert "### Solution\n只有前言" in out
    assert "前言（" not in out
    assert "〈前言〉" not in out


def test_needs_context_prints_every_block():
    body = "## NeedsContext\n\n缺料甲\n\n### 補一\n\n缺料乙\n\n### 補二\n\n缺料丙\n"

    last_blocks = _last_blocks(render_brief(_ticket(body)))

    for expected in ("缺料甲", "缺料乙", "缺料丙"):
        assert expected in last_blocks


def test_heading_inside_multiline_comment_is_not_a_section():
    body = "## Solution\n\n本文\n<!--\n## 假章節\n註解內容\n-->\n尾段\n"

    out = render_brief(_ticket(body))

    assert "假章節" not in out
    assert "註解內容" not in out
    assert "尾段" in out


@pytest.mark.parametrize("fence", ["```", "~~~~"])
def test_truncation_inside_fence_closes_it(fence):
    body = f"## Solution\n\n{fence}text\n{_numbered(200)}\n{fence}\n"

    out = render_brief(_ticket(body))

    assert f"\n{fence}\n[已截斷]" in out


def test_truncation_outside_fence_adds_no_marker():
    body = "## Solution\n\n```text\n短\n```\n" + _numbered(200)

    out = render_brief(_ticket(body))

    assert re.search(r"內容填充文字\n\[已截斷\]", out)
    assert out.count("```") == 2

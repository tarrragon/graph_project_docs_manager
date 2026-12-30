"""公開外流檢查的 ticket ID 正則與框架 SSOT 的漂移檢查。

skill-sync 與 teaching-sync 是零框架依賴的獨立套件（見 skill_sync/cli.py 模組頂部
說明），不 import lib/ticket_id_pattern.py——閘門內的裸格式正則與新格式標籤部分
是該 SSOT 的字面複製。
本測試斷言兩者字面一致，SSOT 修改時能被此測試捕捉，而非任由兩處各自 compile
悄悄分歧（lib/ticket_id_pattern.py docstring 記載的既有覆轍：hooks 全域曾有
約 10 處各自定義，比對行為不一致而產生跨處判定漂移）。

本測試刻意放在專案層級（.claude/hooks/tests/），不在 skill-sync 自身目錄
內——若放進 skill 目錄，測試原始碼本身含框架共用工具模組的字面路徑引用會被
閘門自己的 consumer-path 判準命中，形成自我指涉違規。
"""
import sys
from pathlib import Path

_hooks_dir = Path(__file__).resolve().parent.parent  # .claude/hooks
_project_root = _hooks_dir.parent.parent  # 專案根
_skill_sync_dir = _project_root / ".claude" / "skills" / "skill-sync"

_teaching_scripts_dir = _project_root / ".claude" / "skills" / "teaching-sync" / "scripts"

for _dir in (_hooks_dir, _skill_sync_dir, _teaching_scripts_dir):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

import pytest  # noqa: E402

from lib import ticket_id_pattern as P  # noqa: E402
from lib.ticket_id_pattern import _TAG, BARE_BOTH_BOUNDED_RE, SEARCH_WITH_SUFFIX_RE  # noqa: E402
from skill_sync.cli import (  # noqa: E402
    _BARE_TICKET_ID_RE,
    _TAG_TICKET_ID_RE,
    _scan_line_for_violations,
)
from submit_material import STATIC_SCAN_RULES  # noqa: E402

# 新格式票號由片段組裝，原始碼不含完整實例
_T = "K7" + "M"
_ID = f"{_T}-0042"


def _teaching_ticket_patterns():
    return [rule for category, rule in STATIC_SCAN_RULES if category == "ticket ID"]


def _skill_sync_hits(line):
    return [v for v in _scan_line_for_violations("a.md", 1, line) if v.kind == "ticket-id"]


def _teaching_hits(line):
    return [p for p in _teaching_ticket_patterns() if p.search(line)]


def test_both_copies_contain_ssot_tag_literal():
    teaching = [p for p in _teaching_ticket_patterns() if _TAG in p.pattern]
    assert len(teaching) == 1
    assert _TAG in _TAG_TICKET_ID_RE.pattern
    assert teaching[0].pattern == _TAG_TICKET_ID_RE.pattern


def test_copies_equal_ssot_leak_core():
    """整條樣式（含前後邊界）與 SSOT 的外流檢查核心逐字相同。"""
    assert _TAG_TICKET_ID_RE.pattern == P._LEAK_TAG_CORE


@pytest.mark.parametrize(
    "line",
    [
        f"見 {_ID}",
        f"票{_ID}的",
        f"{_ID}.1.2",
        f"feat/{_T}-12345",
        f"wt-{_ID}",
        f"{_ID}_x",
        f"a%2F{_ID}",
        f"a%2f{_ID}",
        f"a%23{_ID}",
        rf"a\n{_ID}",
        rf"a\t{_ID}",
    ],
)
def test_new_format_blocked_by_both(line):
    assert len(_skill_sync_hits(line)) == 1
    assert _teaching_hits(line)


@pytest.mark.parametrize(
    "line",
    [
        "RFC-2119",
        "CVE-2024-1234",
        "ADR-0042",
        "ISO-8601",
        "2026-12-29",
        "PC-GPD-081",
        f"{_T}-042",
        "UTF8-0042",
        _ID.lower(),
    ],
)
def test_lookalikes_allowed_by_both(line):
    assert _skill_sync_hits(line) == []
    assert _teaching_hits(line) == []


def test_portability_allow_line_is_not_blocked():
    assert _skill_sync_hits(f"{_ID} <!-- portability-allow -->") == []


@pytest.mark.parametrize("line", [f"見 {_ID}", f"{_ID}.1.2", f"feat/{_ID}"])
def test_ssot_hits_are_hit_by_both(line):
    assert SEARCH_WITH_SUFFIX_RE.search(line)
    assert _skill_sync_hits(line)
    assert _teaching_hits(line)


def test_skill_sync_bare_ticket_id_regex_matches_ssot_literal():
    """cli.py 的裸格式正則字面須與 SSOT 的 BARE_BOTH_BOUNDED_RE 逐字一致。"""
    assert _BARE_TICKET_ID_RE.pattern == BARE_BOTH_BOUNDED_RE.pattern

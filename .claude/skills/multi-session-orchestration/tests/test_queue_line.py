"""queue_line.py 測試：與 line-board lanes.ts 讀同一份 queue-line-cases.json，斷言分類相同。

1. parse_lanes 逐筆等於案例表 expect（lanes.test.ts 對同一表做同樣斷言）
2. is_current_lane 與 statusline_lane.active_lanes 逐筆等於案例表推導的現行線
   （ended 為 null 且 tickets 非空；lanes.test.ts 以看板判定比對同一推導）
3. E2 正向對照：無票號與附說明收線的行，舊的狀態列判定（只排除（無）／（結束））會當成現行線，新判定不會
"""

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import queue_line as ql  # noqa: E402
import statusline_lane  # noqa: E402

CASES_JSON = (
    Path(__file__).resolve().parents[2] / "line-board" / "tests" / "queue-line-cases.json"
)
CASES = json.loads(CASES_JSON.read_text(encoding="utf-8"))["cases"]
IDS = [c["name"] for c in CASES]


def expected_current(case):
    return {lane["lane"]: lane["session"] for lane in case["expect"] if lane["ended"] is None and lane["tickets"]}


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_parse_lanes_matches_shared_case(case):
    assert ql.parse_lanes(case["text"], case["prefix"]) == case["expect"]


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_is_current_lane_matches_shared_case(case):
    lanes = ql.parse_lanes(case["text"], case["prefix"])
    assert {lane["lane"]: lane["session"] for lane in lanes if ql.is_current_lane(lane)} == expected_current(case)


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_statusline_active_lanes_matches_shared_case(case):
    assert statusline_lane.active_lanes(case["text"], case["prefix"]) == expected_current(case)


def _old_statusline_active(text):
    """改用共用模組前的狀態列判定：只排除恰為（無）或（結束）的行。"""
    return {line["lane"]: line["session"] for line in ql.parse_lane_lines(text) if line["queue"] not in ("（無）", "（結束）")}


@pytest.mark.parametrize(
    "queue",
    ["待命，等用戶裁定", " → ", "", "無（今天收工）", "（無）（全數終態）"],
)
def test_e2_text_only_or_noted_end_is_not_current(queue):
    text = "## Solution\n**L5 現行佇列**（s-a）：%s\n" % queue
    assert _old_statusline_active(text) == {5: "s-a"}  # 舊判定照常顯示為現行線
    assert statusline_lane.active_lanes(text, "0.5.0-W1-") == {}


def test_ticket_prefix_of():
    assert ql.ticket_prefix_of("0.5.0-W1-349") == "0.5.0-W1-"
    assert ql.ticket_prefix_of("v1.2.3-W4-005.1") == "1.2.3-W4-"
    assert ql.ticket_prefix_of("coord") is None


def test_wave_id_needs_prefix_to_count_as_ticket():
    """W<波次>-<序號> 寫法要有前綴才能補全；狀態列以協調票檔名推導前綴，否則該線會被當成無票號。"""
    text = "## Solution\n**L5 現行佇列**（s-a）：W3-012\n"
    assert statusline_lane.active_lanes(text, "0.5.0-W1-") == {5: "s-a"}
    assert statusline_lane.active_lanes(text, "") == {}


# ---------------------------------------------------------------- 新票號格式（<標籤>-<流水號>）
TAG = "K7M"
OTHER_TAG = "AB2"
TAG_PREFIX = TAG + "-"
LEGACY_PREFIX = "4.0.0-W1-"


def _new_id(tag, number):
    return "-".join((tag, number))


def _pairs(queue, prefix):
    return [(t["id"], t["note"]) for t in ql.parse_queue(queue, prefix)]


@pytest.mark.parametrize(
    "prefix, queue, expected",
    [
        (LEGACY_PREFIX, "1043 → 0042", [(LEGACY_PREFIX + "1043", ""), (LEGACY_PREFIX + "0042", "")]),
        (TAG_PREFIX, "0042 → 0043.1.2 ∥ 12345",
         [(TAG_PREFIX + "0042", ""), (TAG_PREFIX + "0043.1.2", ""), (TAG_PREFIX + "12345", "")]),
        (TAG_PREFIX, "100", []),
        (TAG_PREFIX, "W1-100", []),
        (LEGACY_PREFIX, "2026-12-29 開工", []),
        (TAG_PREFIX, "1043abc", []),
        (TAG_PREFIX, "0042.1（待合併）", [(TAG_PREFIX + "0042.1", "（待合併）")]),
        (TAG_PREFIX, "0042待合併", [(TAG_PREFIX + "0042", "待合併")]),
        (TAG_PREFIX, _new_id(OTHER_TAG, "0007"), [(_new_id(OTHER_TAG, "0007"), "")]),
        (TAG_PREFIX, "2026-12-29", []),
    ],
    ids=["legacy-four-digits", "tag-serials", "tag-three-digits", "tag-wave-form", "date-with-text",
         "ascii-suffix", "sub-serial-note", "cjk-adjacent", "other-tag-full-id", "date"],
)
def test_ticket_id_formats(prefix, queue, expected):
    assert _pairs(queue, prefix) == expected


@pytest.mark.parametrize(
    "coordinator, expected",
    [
        ("0.5.0-W1-349", "0.5.0-W1-"),
        ("0.5.0-W1-349.1", "0.5.0-W1-"),
        (_new_id(TAG, "0042"), TAG_PREFIX),
        (_new_id(TAG, "0042.1"), TAG_PREFIX),
        (_new_id(TAG, "042"), None),
        ("RFC-2119", None),
        ("W10-0001", None),
        (_new_id(TAG, "0042") + "-說明", None),
        ("待定", None),
    ],
)
def test_ticket_prefix_of_formats(coordinator, expected):
    assert ql.ticket_prefix_of(coordinator) == expected

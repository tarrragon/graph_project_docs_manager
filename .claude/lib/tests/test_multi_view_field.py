"""multi_view_field：欄位行定位與取值的單一定義。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_claude_dir = Path(__file__).resolve().parents[2]
if str(_claude_dir) not in sys.path:
    sys.path.insert(0, str(_claude_dir))

from lib.multi_view_field import effective_field, iter_field_lines, iter_writable_fields  # noqa: E402

KEY = "multi_view_status"


def _value(section: str):
    return effective_field(section, KEY)[0]


@pytest.mark.parametrize(
    "line",
    [
        "multi_view_status: skipped",
        "- multi_view_status: skipped",
        "* multi_view_status: skipped",
        "  - Multi_View_Status：Skipped",
        "multi_view_status: `skipped`",
    ],
)
def test_accepted_line_forms(line):
    assert _value(line + "\n") == "skipped"


@pytest.mark.parametrize("alias", ["n/a", "NA", "n_a"])
def test_na_aliases_normalize(alias):
    assert _value(f"{KEY}: {alias}") == "n_a"


def test_group_one_keeps_indent_and_list_marker():
    hit = iter_field_lines(f"text\n\n  - {KEY}: skipped\n")[0]

    assert hit.group(1) == "  - "


def test_all_lines_in_order_and_last_is_effective():
    section = f"{KEY}: done\n- {KEY}: reviewed\n"

    assert [h.group(2) for h in iter_field_lines(section)] == ["done", "reviewed"]
    assert _value(section) == "reviewed"


@pytest.mark.parametrize("section", ["", "說明文字\n", f"{KEY}:\n", f"提到 {KEY}: x 的句子"])
def test_no_field_line(section):
    assert effective_field(section, KEY) == (None, None)


@pytest.mark.parametrize(
    "hidden",
    [f"```\n{KEY}: done\n```", f"~~~yaml\n{KEY}: done\n~~~", f"<!--\n{KEY}: done\n-->"],
)
def test_fenced_and_commented_lines_are_ignored(hidden):
    assert _value(f"{KEY}: skipped\n{hidden}\n") == "skipped"


def test_nested_yaml_value_spans_lines():
    assert _value(f"{KEY}:\n  status: skipped\n") == "status: skipped"


@pytest.mark.parametrize("marker", ["", "- "])
def test_empty_line_does_not_swallow_next_field_line(marker):
    assert _value(f"{KEY}:\n{marker}{KEY}: skipped\n") == "skipped"


def test_empty_line_does_not_capture_across_fence():
    assert _value(f"{KEY}:\n```\nx\n```\n後文\n") is None


VALUES = ("reviewed", "skipped", "n_a")


def _ranges(section: str) -> list:
    return [hit.group() for hit in iter_writable_fields(section, KEY, VALUES)]


@pytest.mark.parametrize("heading", ["### 自檢結果", "  ### 自檢結果"])
def test_heading_is_not_taken_as_value(heading):
    assert effective_field(f"{KEY}:\n\n{heading}\n內文\n", KEY) == (None, None)


@pytest.mark.parametrize("tail", [
    "\n\n### 自檢結果", "\n\n---", "\n  ---", "\n內文", "\n\n  縮排內文", "\n- 發現一", "\n  - 發現一",
    "\n  reviewers: [linux]", "\n  status: done", "\n\nskipped", "",
])
def test_writable_range_is_the_field_line_only(tail):
    assert _ranges(f"{KEY}:{tail}\n") == [f"{KEY}:"]


@pytest.mark.parametrize("line", [
    f"{KEY}: done", f"{KEY}:\nskipped", f"{KEY}:\n  n/a", f"{KEY}:\n  status: skipped", f"{KEY}:\nstatus: `reviewed`",
])
def test_writable_range_includes_old_value(line):
    assert _ranges(line + "\n尾\n") == [line]


@pytest.mark.parametrize("section", [
    f"{KEY}: <!-- 待補 -->\n", f"{KEY}: <!-- 擇一\n填寫 -->\n", f"<!-- 說明\n多行 --> {KEY}:\n",
])
def test_empty_field_sharing_a_line_with_comment_is_not_writable(section):
    assert _ranges(section) == []

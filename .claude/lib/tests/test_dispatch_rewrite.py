"""lib/dispatch_rewrite.py：派發 prompt 解析、接手判斷與保留行。"""

from pathlib import Path

import pytest

from lib import dispatch_rewrite as dr

TICKET = "0.0.0-W1-001"
CLAIM = f"認領：`ticket track claim {TICKET} --as thyme-python-developer`"
HANDWRITTEN = [
    f"Ticket: {TICKET}",
    "## 任務",
    "把函式改名",
    CLAIM,
    "不得改版號檔。",
    "回報附盤點表。",
]


def _skeleton_module():
    return dr._load_skeleton_module()


def _build(**overrides) -> str:
    values = dict(
        kind="normal", ticket_id=TICKET, task_summary="{一句話動作描述，≤ 40 字}",
        agent_name="thyme-python-developer", isolation="worktree",
        test_entries=["uv --directory <checkout>/.claude/hooks run pytest"],
    )
    values.update(overrides)
    return _skeleton_module().build_skeleton(**values)


def _write_ticket(root: Path, status: str) -> None:
    directory = root / "docs" / "work-logs" / "v0" / "v0.0" / "v0.0.0" / "tickets"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{TICKET}.md").write_text(
        f"---\nid: {TICKET}\nstatus: {status}\n---\n\n# Execution Log\n", encoding="utf-8"
    )


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "CLAUDE.md").write_text("# t\n", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("HOOK_TEST_ISOLATION", "1")
    from lib import hook_base

    hook_base.clear_project_root_cache()
    return tmp_path


def _input(lines, agent="thyme-python-developer") -> dict:
    return {"prompt": "\n".join(lines), "subagent_type": agent}


def test_handwritten_prompt_with_claim_line_is_parsed_without_loss():
    parsed = dr.parse_dispatch_prompt("\n".join(HANDWRITTEN))

    assert parsed.ticket_id == TICKET
    assert parsed.task_summary == "把函式改名"
    assert parsed.individual == ["不得改版號檔。", "回報附盤點表。"]
    assert parsed.complete_skeleton is False
    assert parsed.line_count == len(HANDWRITTEN)
    is_skeleton = _skeleton_module().is_skeleton_line
    for line in HANDWRITTEN[1:]:
        assert is_skeleton(line) or line == parsed.task_summary or line in parsed.individual


@pytest.mark.parametrize(
    "lines",
    [
        ["請做事", CLAIM],
        ["Dispatch-Mode: readonly", f"Ticket: {TICKET}", CLAIM],
        [f"Ticket: {TICKET}（背景參考）", CLAIM],
        [f"Ticket: {TICKET}", "審查這張票的做法"],
        [f"Ticket: {TICKET}", "## 任務", "審查這張票"],
        [],
    ],
    ids=["no-ticket", "dispatch-mode-first", "trailing-note", "no-claim", "summary-no-claim", "empty"],
)
def test_out_of_scope_prompts_return_none(lines):
    assert dr.parse_dispatch_prompt("\n".join(lines)) is None


@pytest.mark.parametrize(
    "line",
    [
        "不要執行 ticket track claim",
        f"不要執行 ticket track claim {TICKET}",
        "確認 `ticket track claim` 的錯誤訊息",
        "重現 ticket track claim 0.0.0-W1-002 的錯誤訊息",
        f"重現 ticket track claim {TICKET}1 的錯誤訊息",
        f"重現 ticket track claim {TICKET}.1 的錯誤訊息",
    ],
    ids=["negated-no-id", "negated-own-id", "command-only", "other-id", "id-prefix", "child-id"],
)
def test_handwritten_mention_is_not_a_claim_line(line):
    assert dr.parse_dispatch_prompt(f"Ticket: {TICKET}\n{line}") is None


@pytest.mark.parametrize("word", ["不要", "不得", "不可", "不需", "不用", "無須", "勿", "禁止", "別"])
def test_every_negation_word_disqualifies_claim_line(word):
    prompt = f"Ticket: {TICKET}\n{word}執行 ticket track claim {TICKET}"
    assert dr.parse_dispatch_prompt(prompt) is None


@pytest.mark.parametrize(
    "word",
    ["不應", "不准", "do not ", "Do Not ", "DO NOT ", "don't ", "Don't ", "DON\u2019T ", "don\u2019t "],
)
def test_added_negation_words_disqualify_claim_line(word):
    prompt = f"Ticket: {TICKET}\n{word}run ticket track claim {TICKET} --as x"
    assert dr.parse_dispatch_prompt(prompt) is None


@pytest.mark.parametrize(
    "line",
    [
        f"先認領：ticket track claim {TICKET} --as x",
        f"先認領：ticket track claim `{TICKET}` --as x",
        f"開工前執行 `ticket track claim {TICKET}`。",
    ],
    ids=["plain", "backticked-id", "trailing-punctuation"],
)
def test_handwritten_claim_line_with_own_ticket_is_taken_over(line):
    assert dr.parse_dispatch_prompt(f"Ticket: {TICKET}\n{line}").individual == [line]


def test_ticket_line_only_is_taken_over(project):
    _write_ticket(project, "pending")
    assert dr.takeover(_input([f"Ticket: {TICKET}"])).ticket_id == TICKET


def test_takeover_accepts_pending_ticket(project):
    _write_ticket(project, "pending")
    assert dr.takeover(_input(HANDWRITTEN)) is not None


@pytest.mark.parametrize("status", ["in_progress", "completed", None])
def test_takeover_rejects_non_pending_or_missing_ticket(project, status):
    if status:
        _write_ticket(project, status)
    assert dr.takeover(_input(HANDWRITTEN)) is None


def test_takeover_rejects_empty_subagent_type(project):
    _write_ticket(project, "pending")
    assert dr.takeover(_input(HANDWRITTEN, agent="")) is None


def test_takeover_rejects_complete_skeleton(project):
    _write_ticket(project, "pending")
    assert dr.takeover(_input(_build().splitlines())) is None


def _altered(skeleton: str) -> list:
    """測試入口行、票號、代理人名三處各改一字。"""
    entry = next(ln for ln in skeleton.splitlines() if ln.startswith("測試入口"))
    return [
        entry.replace("run pytest", "run pytest -x"),
        "認領：`ticket track claim 0.0.0-W1-002 --as thyme-python-developer`",
        f"認領：`ticket track claim {TICKET} --as thyme-python-developes`",
    ]


def test_lines_to_preserve_keeps_altered_placeholder_positions():
    skeleton = _build()
    altered = _altered(skeleton)

    preserved = dr.lines_to_preserve("\n".join([skeleton, *altered]), skeleton)

    assert preserved == altered
    is_skeleton = _skeleton_module().is_skeleton_line
    assert all(is_skeleton(line) for line in altered)


def test_lines_to_preserve_ignores_untouched_skeleton_and_note_hint():
    skeleton = _build()
    hinted = _build(has_note=True)
    assert skeleton != hinted
    assert dr.lines_to_preserve(skeleton, skeleton) == []
    assert dr.lines_to_preserve(hinted, skeleton) == []


def test_lines_to_preserve_without_preview_returns_every_non_blank_line():
    prompt = "\n".join(["甲", "", "  乙  ", _build(task_summary="把函式改名")])
    expected = [ln.strip() for ln in prompt.splitlines() if ln.strip()]
    assert dr.lines_to_preserve(prompt, None) == expected


@pytest.mark.parametrize(
    "policy_line,expected",
    [
        (None, "agent"),
        ("Commit policy: PM 統一 commit，agent 不執行 git commit（完成後回報變更檔案清單）。", "pm"),
        ("Commit policy: none（本次派發不涉及 git commit）。", "none"),
    ],
)
def test_commit_policy(policy_line, expected):
    lines = HANDWRITTEN + ([policy_line] if policy_line else [])
    assert dr.parse_dispatch_prompt("\n".join(lines)).commit_policy == expected


@pytest.mark.parametrize(
    "closing,expected",
    [
        ("收尾：填 Solution → `ticket track complete 0.0.0-W1-001`。", True),
        ("收尾：commit 後回報 PM。", False),
        (None, False),
    ],
)
def test_closing_complete(closing, expected):
    lines = HANDWRITTEN + ([closing] if closing else [])
    assert dr.parse_dispatch_prompt("\n".join(lines)).closing_complete is expected

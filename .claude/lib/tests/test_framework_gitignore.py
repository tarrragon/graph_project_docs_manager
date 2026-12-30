"""框架忽略清單產生器（純函式），以 git check-ignore 逐檔核對產出。"""

import subprocess
import sys
from pathlib import Path

import pytest

CLAUDE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CLAUDE_ROOT))

from lib.framework_gitignore import (  # noqa: E402
    BEGIN_MARKER,
    END_MARKER,
    drop_skill,
    framework_entries,
    has_header,
    ignore_lines,
    kept_files,
    lists_skill,
    worktreeinclude_text,
)
from lib.framework_untrack import HEADER_PREFIX  # noqa: E402
from lib.sync_exclude_manifest import should_exclude_on_pull  # noqa: E402

UPSTREAM = [
    "VERSION",
    "settings.json",
    "hooks/a.py",
    "hooks/lib/b.py",
    "rules/core/x.md",
    "references/r.md",
    "error-patterns/process-compliance/PC-001.md",
    "skills/README.md",
    "skills/foo/SKILL.md",
    "skills/foo/scripts/f.py",
    "skills/bar/SKILL.md",
    "agents/one.md",
    "commands/go.md",
    ".github/ISSUE_TEMPLATE/x.md",
    "plans/p.md",
]

OWN = [
    "hooks/mine.py",
    "hooks/sub dir/中文 檔.py",
    "rules/core/[x]*?.md",
    "references/mine.md",
    "error-patterns/process-compliance/PC-900-mine.md",
    "project-integration/merge-gate.yaml",
    "skills/foo/references/project-integration/n.md",
    "skills/own/SKILL.md",
]


def _ignored(repo: Path, rels: list[str]) -> set[str]:
    result = subprocess.run(
        ["git", "-C", str(repo), "check-ignore", "--no-index", "-z", "--stdin"],
        input="".join(f".claude/{r}\0" for r in rels).encode(),
        capture_output=True,
    )
    assert result.returncode in (0, 1), result.stderr
    return {p.decode().removeprefix(".claude/") for p in result.stdout.split(b"\0") if p}


def _repo(tmp_path: Path, lines: list[str], files: list[str]) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for rel in files:
        path = tmp_path / ".claude" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    (tmp_path / ".claude/.gitignore").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tmp_path


def _lines(own_tracked=(), preserve=frozenset(), upstream=UPSTREAM, version="1.0.0"):
    entries = framework_entries(upstream, own_tracked)
    keep = kept_files(set(preserve), set(own_tracked), upstream, OWN + list(upstream))
    return ignore_lines(version, entries, keep)


def test_entries_levels_and_exclusions():
    entries = framework_entries(UPSTREAM, [])

    assert {"VERSION", "settings.json", "hooks/", "rules/", "skills/foo/"} <= set(entries)
    assert {"skills/README.md", "agents/one.md", "commands/go.md"} <= set(entries)
    assert not [e for e in entries if e.startswith((".github", "plans", "skills/foo/s"))]


@pytest.mark.parametrize(
    "tracked, missing",
    [
        ("skills/foo/scripts/f.py", "skills/foo/"),
        ("agents/one.md", "agents/one.md"),
        ("commands/go.md", "commands/go.md"),
    ],
)
def test_own_tracked_framework_items_are_not_listed(tracked, missing):
    assert missing not in framework_entries(UPSTREAM, [tracked])


def test_own_tracked_does_not_drop_whole_directories():
    assert "hooks/" in framework_entries(UPSTREAM, ["hooks/a.py"])


def test_framework_ignored_and_own_files_not(tmp_path):
    preserve = {"error-patterns/process-compliance/PC-001.md"}
    lines = _lines(own_tracked=OWN, preserve=preserve)
    upstream = [
        u for u in UPSTREAM if not u.startswith((".github", "plans", "skills/foo"))
    ]
    repo = _repo(tmp_path, lines, UPSTREAM + OWN)

    ignored = _ignored(repo, upstream + OWN + [".gitignore"])

    assert ignored == set(upstream) - preserve


def test_exceptions_open_one_level_at_a_time():
    lines = _lines(own_tracked=["hooks/lib/mine.py"])

    start = lines.index("/hooks/*")
    assert lines[start : start + 4] == [
        "/hooks/*",
        "!/hooks/lib/",
        "/hooks/lib/*",
        "!/hooks/lib/mine.py",
    ]


def test_header_and_determinism():
    first = _lines(own_tracked=OWN)

    assert first[0] == f"{HEADER_PREFIX}1.0.0（由 sync-pull 產生，不要手改）"
    assert has_header("\n".join(first))
    assert not has_header("*\n")
    assert first == _lines(own_tracked=list(reversed(OWN)))


def test_one_more_upstream_skill_adds_one_line():
    before = _lines()
    after = _lines(upstream=UPSTREAM + ["skills/newone/SKILL.md"])

    assert set(after) - set(before) == {"/skills/newone/"}
    assert len(after) == len(before) + 1


def _matched(repo: Path, include: str) -> set[str]:
    """git 以 include 為忽略規則時匹配到的未追蹤檔（相對 repo 根）。"""
    (repo / "inc").write_bytes(include.encode("utf-8"))
    result = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z", "-o", "-i", f"--exclude-from={repo / 'inc'}"],
        capture_output=True,
        check=True,
    )
    return {p.decode() for p in result.stdout.split(b"\0") if p}


def _tree(repo: Path, files: list[str]) -> Path:
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for rel in files:
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    return repo


def test_worktreeinclude_skips_nested_local_artifacts(tmp_path):
    framework = [f".claude/{u}" for u in ("VERSION", "hooks/a.py", "hooks/lib/b.py",
                                          "skills/foo/SKILL.md", "skills/foo/scripts/f.py")]
    artifacts = [
        ".claude/hooks/hook-logs/a.log",
        ".claude/skills/foo/.venv/lib/python/site.py",
        ".claude/skills/foo/scripts/__pycache__/f.cpython.pyc",
        ".claude/skills/foo/.pytest_cache/v",
        ".claude/skills/foo/.skill-sync-base",
        ".claude/hooks/.sync-state.json",
        ".claude/settings.local.json",
        ".claude/hook-logs/x.log",
        ".claude/worktrees/w/a",
    ]
    repo = _tree(tmp_path, framework + artifacts)

    include = worktreeinclude_text("", framework_entries(UPSTREAM, []))

    assert _matched(repo, include) == set(framework)


def test_worktreeinclude_block_goes_first_and_keeps_user_rules(tmp_path):
    entries = framework_entries(UPSTREAM, [])
    existing = "# mine\r\n/.claude/mine/\n\nlocal.env"
    repo = _tree(tmp_path, [".claude/mine/a", ".claude/mine/deep/b", "local.env",
                            ".claude/hooks/a.py"])

    text = worktreeinclude_text(existing, entries)

    assert text.startswith(f"{BEGIN_MARKER}\n/.claude/")
    assert text.endswith(f"{END_MARKER}\n{existing}")
    assert worktreeinclude_text(text, entries) == text
    assert _matched(repo, text) == {
        ".claude/mine/a", ".claude/mine/deep/b", "local.env", ".claude/hooks/a.py"
    }


def test_worktreeinclude_block_not_at_head_moves_to_head(tmp_path):
    old = f"{BEGIN_MARKER}\n/.claude/gone/\n{END_MARKER}\n"
    entries = framework_entries(UPSTREAM, [])
    repo = _tree(tmp_path, [".claude/mine/a", ".claude/other/b"])

    text = worktreeinclude_text(f"/.claude/mine/\n{old}/.claude/other/\n", entries)

    assert text.startswith(f"{BEGIN_MARKER}\n")
    assert text.endswith(f"{END_MARKER}\n/.claude/mine/\n/.claude/other/\n")
    assert text.count(BEGIN_MARKER) == 1 and "gone" not in text
    assert _matched(repo, text) == {".claude/mine/a", ".claude/other/b"}


def test_worktreeinclude_matches_every_real_framework_file(tmp_path):
    listed = subprocess.run(
        ["git", "-C", str(CLAUDE_ROOT), "ls-files", "-z"], capture_output=True
    ).stdout.decode()
    real = [f for f in listed.split("\0") if f and not should_exclude_on_pull(Path(f))]
    if not real:
        pytest.skip("框架未納入版控，沒有清單可用")
    expected = {f".claude/{f}" for f in real}
    repo = _tree(tmp_path, sorted(expected))

    include = worktreeinclude_text("", framework_entries(real, []))

    assert _matched(repo, include) == expected


def test_project_files_inside_framework_skill_do_not_keep_it_out():
    own = ["skills/foo/references/project-integration/n.md", "skills/bar/mine.md"]

    entries = framework_entries(UPSTREAM, own)

    assert "skills/foo/" in entries and "skills/bar/" not in entries


def test_owned_match_ignores_case():
    assert "skills/foo/" not in framework_entries(UPSTREAM, ["Skills/Foo/mine.md"])
    assert framework_entries(["skills/Big/SKILL.md"], ["skills/big/mine.md"]) == []


def test_kept_files_compares_upstream_ignoring_case():
    assert kept_files(set(), ["Hooks/A.py"], UPSTREAM, []) == set()


def test_ignore_lines_compares_keep_ignoring_case(tmp_path):
    lines = ignore_lines("1", ["agents/one.md", "hooks/"], {"Agents/One.md", "Hooks/mine.py"})

    assert "/agents/one.md" not in lines
    assert "!/hooks/mine.py" in lines and "/hooks/" not in lines


@pytest.mark.parametrize(
    "existing",
    [
        f"{BEGIN_MARKER}\n",
        f"{END_MARKER}\n",
        f"{END_MARKER}\n{BEGIN_MARKER}\n",
        f"{BEGIN_MARKER}\n{BEGIN_MARKER}\n{END_MARKER}\n",
    ],
)
def test_unpaired_markers_raise(existing):
    with pytest.raises(ValueError):
        worktreeinclude_text(existing, ["VERSION"])


def test_drop_skill_handles_plain_and_layered_forms():
    plain = "\n".join(_lines()) + "\n"
    layered = "\n".join(_lines(own_tracked=["skills/bar/mine.md"], preserve={"skills/foo/scripts"}))

    assert lists_skill(plain, "foo") and lists_skill(layered, "foo")
    assert not lists_skill(plain, "fo") and not lists_skill(plain, "own")
    for text in (plain, layered):
        dropped = drop_skill(text, "foo")
        assert "skills/foo/" not in dropped
        assert "/hooks/" in dropped
    user = "/.claude/skills/foo/mine\n/skills/foo/x\n!/skills/foo/y\n"
    wti = worktreeinclude_text(user, framework_entries(UPSTREAM, []))
    dropped = drop_skill(wti, "foo")
    assert "/.claude/skills/foo/**" in wti and "/.claude/skills/foo/**" not in dropped
    assert "/.claude/skills/bar/**" in dropped
    assert dropped.endswith(user)

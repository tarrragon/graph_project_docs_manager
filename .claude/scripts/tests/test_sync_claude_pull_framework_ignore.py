"""--list-local-changes、--write-framework-ignore、--track-skill 與拉取後重寫忽略清單。

沿用 install_mode 測試的本機假上游（不連網）；需要守衛的案例把真實
git-ref-transaction-content-guard 掛成拋棄式專案的 reference-transaction hook。
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_sync_claude_pull_install_mode import (  # noqa: E402
    CLAUDE_ROOT,
    SCRIPT,
    Box,
    commit,
    git,
    ok,
    refused,
    write,
)

from lib.framework_untrack import HEADER_PREFIX  # noqa: E402

GUARD = CLAUDE_ROOT / "hooks" / "git-ref-transaction-content-guard.py"
EXTRA = {
    "skills/foo/scripts/run.py": "RUN = 1\n",
    "agents/helper.md": "helper\n",
    "hooks/lib/util.py": "U = 1\n",
}
ROOT_IGNORE = ".claude/hook-logs/\n.claude/.sync-state.json\n__pycache__/\n"
OWN = {
    "hooks/mine.py": "M\n",
    "hooks/my dir/中文 檔.py": "M\n",
    "rules/own.md": "o\n",
    "references/own.md": "o\n",
    "error-patterns/process-compliance/PC-900-mine.md": "# PC-900\n",
    "project-integration/merge-gate.yaml": "a: 1\n",
    "sync-preserve.yaml": "preserve:\n  - error-patterns/process-compliance/PC-900-mine.md\n",
}


def make_box(tmp_path: Path, tracked: bool) -> Box:
    """tracked=True：框架 1.0.0 與自建檔都納入版控；False：框架被忽略。"""
    box = Box(tmp_path, EXTRA)
    git(box.project, "symbolic-ref", "HEAD", "refs/heads/main")
    write(box.project, {".gitignore": ROOT_IGNORE})
    (box.claude / ".gitignore").unlink()
    if tracked:
        write(box.claude, OWN)
    else:
        exclude = ["VERSION", "settings.json", "hooks/", "rules/", "skills/", "agents/"]
        write(box.project, {".git/info/exclude": "".join(f".claude/{e}\n" for e in exclude)})
    box.disk()
    box.base(box.v1)
    return box


def install_guard(box: Box) -> None:
    hook = box.project / ".git" / "hooks" / "reference-transaction"
    hook.write_text(f'#!/bin/sh\nexec uv run --quiet --script "{GUARD}" "$@"\n')
    hook.chmod(0o755)


def tracked_files(box: Box) -> set[str]:
    return set(git(box.project, "-c", "core.quotepath=false", "ls-files").splitlines())


def ignore_text(box: Box) -> str:
    return box.read(".gitignore")


def assert_nothing_written(box: Box, before: dict[str, str]) -> None:
    assert box.snapshot() == before
    assert not (box.project / ".worktreeinclude").exists()


# ---- --list-local-changes ----


@pytest.mark.parametrize("tracked", [True, False])
def test_list_local_changes(tmp_path, tracked):
    box = make_box(tmp_path, tracked)
    write(box.claude, {"hooks/a.py": "mine\n", "skills/foo/SKILL.md": "mine\n"})
    (box.claude / "rules/x.md").write_bytes(b"v1\r\n")
    write(box.claude, {"hooks/fresh.py": "F\n"})
    before = box.snapshot()

    result = box.run("--list-local-changes")

    ok(result)
    changed, own = result.stdout.split("自建檔")
    assert "hooks/a.py" in changed and "skills/foo/SKILL.md" in changed
    assert "rules/x.md" not in changed and "hooks/lib/util.py" not in changed
    assert "未追蹤  .claude/hooks/fresh.py" in own
    if tracked:
        assert "已追蹤  .claude/hooks/mine.py" in own
    assert "hooks/a.py" not in own
    assert_nothing_written(box, before)


@pytest.mark.parametrize("version", [None, "9.9.9\n"])
def test_list_local_changes_without_installed_version(tmp_path, version):
    box = make_box(tmp_path, True)
    if version is None:
        (box.claude / "VERSION").unlink()
    else:
        write(box.claude, {"VERSION": version, "sync-base.json": "{}"})

    result = box.run("--list-local-changes")

    refused(result)
    assert "已停下，未改動任何檔" in result.stdout
    assert "安裝已中止" not in result.stdout


# ---- --write-framework-ignore ----


def test_write_ignore_warns_and_keeps_modified_skill(tmp_path):
    box = make_box(tmp_path, True)
    write(box.claude, {"hooks/a.py": "mine\n", "skills/foo/scripts/run.py": "mine\n"})
    commit(box.project)

    result = box.run("--write-framework-ignore")

    ok(result)
    warnings = [line for line in result.stdout.splitlines() if "[WARNING]" in line]
    assert len(warnings) == 1 and "hooks/a.py" in warnings[0]
    assert ignore_text(box).startswith(f"{HEADER_PREFIX}1.0.0")
    assert "/skills/foo/" not in ignore_text(box)
    assert "+ /agents/helper.md" in result.stdout
    assert "/.claude/hooks/" in (box.project / ".worktreeinclude").read_text("utf-8")
    assert git(box.project, "diff", "--cached", "--name-only") == ""


@pytest.mark.parametrize("marker", ["<!-- skill-overridden -->", None])
def test_tracked_skill_that_pull_does_not_write_stays_tracked(tmp_path, marker):
    box = make_box(tmp_path, True)
    if marker:
        from lib.sync_pull_merge import OVERRIDE_MARKER

        write(box.claude, {"skills/foo/SKILL.md": f"foo\n{OVERRIDE_MARKER}\n"})
    else:
        write(box.claude, {"sync-skills.yaml": "mode: none\n"})
    commit(box.project)

    ok(box.run("--write-framework-ignore"))

    assert "/skills/foo/" not in ignore_text(box)


@pytest.mark.parametrize("flag", [("--write-framework-ignore",), ("--track-skill", "foo")])
@pytest.mark.parametrize("where", ["branch", "worktree"])
def test_flags_stop_outside_main_checkout(tmp_path, flag, where):
    box = make_box(tmp_path, True)
    if where == "branch":
        git(box.project, "checkout", "-q", "-b", "other")
        target = box.project
    else:
        git(box.project, "checkout", "-q", "-b", "other")
        target = tmp_path / "wt"
        git(box.project, "worktree", "add", "-q", str(target), "main")
    before = box.snapshot()

    result = box.run(*flag, project=target)

    refused(result)
    assert "main 分支" in result.stdout
    assert_nothing_written(box, before)
    assert git(target, "status", "--porcelain") == ""


def test_write_ignore_stops_when_root_ignores_claude(tmp_path):
    box = make_box(tmp_path, False)
    write(box.project, {".gitignore": ".claude/\n"})
    before = box.snapshot()

    result = box.run("--write-framework-ignore")

    refused(result)
    assert "忽略了整個 .claude/" in result.stdout
    assert_nothing_written(box, before)


def test_write_ignore_stops_on_unpaired_marker(tmp_path):
    box = make_box(tmp_path, True)
    broken = "# >>> claude-framework（由 sync-pull 產生，不要手改） >>>\n"
    write(box.project, {".worktreeinclude": broken})
    before = box.snapshot()

    result = box.run("--write-framework-ignore")

    refused(result)
    assert "標記不成對" in result.stdout
    assert box.snapshot() == before
    assert (box.project / ".worktreeinclude").read_text("utf-8") == broken


def test_migration_commit_passes_native_guard(tmp_path):
    box = make_box(tmp_path, True)
    write(box.claude, {"skills/foo/SKILL.md": "mine\n"})
    commit(box.project)
    install_guard(box)
    framework = {f".claude/{rel}" for rel in box.v1_files}
    own_before = tracked_files(box) - framework

    ok(box.run("--write-framework-ignore"))
    git(box.project, "rm", "-rq", "--cached", ".claude")
    git(box.project, "add", ".claude", ".worktreeinclude")
    git(box.project, "commit", "-qm", "untrack framework")

    after = tracked_files(box)
    assert after - framework - own_before == {".claude/.gitignore", ".worktreeinclude"}
    assert own_before <= after
    assert ".claude/skills/foo/scripts/run.py" in after
    assert ".claude/hooks/a.py" not in after
    assert (box.claude / "hooks/a.py").is_file()


def test_migration_commit_is_rejected_when_removed_file_changed(tmp_path):
    """對照：守衛確實在作用，上一條的通過不是因為守衛沒跑。"""
    box = make_box(tmp_path, True)
    install_guard(box)
    ok(box.run("--write-framework-ignore"))
    git(box.project, "rm", "-rq", "--cached", ".claude")
    git(box.project, "add", ".claude", ".worktreeinclude")
    write(box.claude, {"hooks/a.py": "changed\n"})

    with pytest.raises(subprocess.CalledProcessError):
        git(box.project, "commit", "-qm", "untrack framework")


# ---- 一般拉取重寫忽略清單 ----


def _add_upstream_skill(box: Box) -> None:
    write(box.upstream, {"skills/newone/SKILL.md": "n\n", "VERSION": "1.3.0\n"})
    commit(box.upstream)
    git(box.upstream, "tag", "v1.3.0")


def test_pull_rewrites_ignore_list_with_header(tmp_path):
    box = make_box(tmp_path, False)
    ok(box.run("--write-framework-ignore"))
    _add_upstream_skill(box)

    result = box.run()

    ok(result)
    assert "+ /skills/newone/" in result.stdout
    assert "/skills/newone/" in ignore_text(box)
    assert ignore_text(box).startswith(f"{HEADER_PREFIX}1.3.0")
    assert "/.claude/skills/newone/" in (box.project / ".worktreeinclude").read_text("utf-8")
    assert not (box.claude / ".sync-conflicts" / ".gitignore").exists()


@pytest.mark.parametrize("own_text", [None, "own-entry\n"])
def test_pull_without_header_leaves_ignore_files_alone(tmp_path, own_text):
    box = make_box(tmp_path, False)
    if own_text:
        write(box.claude, {".gitignore": own_text})
        commit(box.project)

    result = box.run()

    ok(result)
    ignore = box.claude / ".gitignore"
    assert (ignore.read_text("utf-8") if ignore.exists() else None) == own_text
    assert not (box.project / ".worktreeinclude").exists()
    assert "忽略清單" not in result.stdout


def test_full_overlay_keeps_claude_gitignore(tmp_path):
    box = make_box(tmp_path, True)
    (box.claude / "sync-base.json").unlink()
    write(box.claude, {".gitignore": "own-entry\n"})
    commit(box.project)

    ok(box.run("--confirm-overlay"))

    assert ignore_text(box) == "own-entry\n"


def test_install_leaves_git_status_clean(tmp_path):
    box = make_box(tmp_path, False)
    ok(box.run("--write-framework-ignore"))
    commit(box.project)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(box.project), str(clone))

    ok(box.run("--install", project=clone))

    assert (clone / ".claude/hooks/a.py").is_file()
    assert git(clone, "status", "--porcelain") == ""


# ---- --track-skill ----


def _migrated_box(tmp_path: Path) -> Box:
    box = make_box(tmp_path, False)
    ok(box.run("--write-framework-ignore"))
    # 寫入後由 .claude/.gitignore 接手忽略
    write(box.project, {".git/info/exclude": ""})
    commit(box.project)
    return box


def test_track_skill_restores_when_git_add_refuses(tmp_path):
    box = _migrated_box(tmp_path)
    write(box.project, {".git/info/exclude": ".claude/skills/\n"})
    before = box.snapshot()

    result = box.run("--track-skill", "foo")

    refused(result)
    assert "git add 失敗" in result.stdout
    assert box.snapshot() == before
    assert git(box.project, "status", "--porcelain") == ""


@pytest.mark.parametrize("name", ["nope", "fo"])
def test_track_skill_stops_when_not_listed(tmp_path, name):
    box = _migrated_box(tmp_path)
    before = box.snapshot()

    result = box.run("--track-skill", name)

    refused(result)
    assert f"忽略清單沒有 /skills/{name}/" in result.stdout
    assert box.snapshot() == before
    assert git(box.project, "status", "--porcelain") == ""


def test_track_skill_stops_without_ignore_list(tmp_path):
    box = make_box(tmp_path, False)
    before = box.snapshot()

    refused(box.run("--track-skill", "foo"))

    assert_nothing_written(box, before)


def test_track_skill_then_commit_delta_then_pull(tmp_path):
    box = _migrated_box(tmp_path)
    install_guard(box)

    result = box.run("--track-skill", "foo")

    ok(result)
    assert "已改為由專案追蹤" in result.stdout and "skill-sync push foo" in result.stdout
    assert "/skills/foo/" not in ignore_text(box)
    ok(box.run("--commit-delta"))
    assert git(box.project, "status", "--porcelain") == ""
    assert ".claude/skills/foo/scripts/run.py" in tracked_files(box)
    assert (box.claude / "hooks/a.py").is_file()
    assert git(box.project, "stash", "list") == ""
    assert len(git(box.project, "worktree", "list").splitlines()) == 1

    ok(box.run())
    assert "/skills/foo/" not in ignore_text(box)


def test_commit_delta_still_stops_on_other_staged_change(tmp_path):
    box = _migrated_box(tmp_path)
    ok(box.run("--track-skill", "foo"))
    write(box.project, {"other.txt": "o\n"})
    git(box.project, "add", "other.txt")
    head = git(box.project, "rev-parse", "HEAD")

    result = box.run("--commit-delta")

    assert result.returncode == 1
    assert "other.txt" in result.stdout and ".worktreeinclude" not in result.stdout
    assert git(box.project, "rev-parse", "HEAD") == head


# ---- 會被忽略的專案檔要列出 ----

WARN_HEAD = "下列專案檔會被 git 忽略"


def _warned(stdout: str) -> str:
    """警告段落的檔案清單；沒有警告回空字串。"""
    if WARN_HEAD not in stdout:
        return ""
    return stdout.split(WARN_HEAD, 1)[1].split("要保留：", 1)[0]


def test_write_ignore_lists_project_files_that_become_ignored(tmp_path):
    box = make_box(tmp_path, True)
    write(box.claude, {
        "hooks/untracked.py": "U\n",
        "skills/foo/references/project-integration/new.md": "n\n",
        "mystuff/note.md": "r\n",
    })
    git(box.project, "add", ".claude/mystuff/note.md")
    git(box.project, "commit", "-qm", "r")
    # 整個目錄被根 .gitignore 忽略時，.claude/.gitignore 的例外救不回來
    write(box.project, {".gitignore": ROOT_IGNORE + ".claude/mystuff/\n"})

    result = box.run("--write-framework-ignore")

    ok(result)
    warned = _warned(result.stdout)
    assert ".claude/hooks/untracked.py" in warned
    assert ".claude/skills/foo/references/project-integration/new.md" in warned
    assert ".claude/mystuff/note.md" in warned
    assert "hooks/mine.py" not in warned and "hooks/a.py" not in warned
    assert "git add -f" in result.stdout
    assert "專案根 .gitignore 或 git 全域忽略設定" in result.stdout


# ---- 兩個忽略清單檔不是 UTF-8 ----

BIG5 = "# 註解\nx.txt\n".encode("big5")
NOT_UTF8_FILES = [".claude/.gitignore", ".worktreeinclude"]


@pytest.mark.parametrize("rel", NOT_UTF8_FILES)
@pytest.mark.parametrize("flag", [("--write-framework-ignore",), ("--track-skill", "foo")])
def test_flags_stop_on_non_utf8_file(tmp_path, flag, rel):
    box = _migrated_box(tmp_path)
    (box.project / rel).write_bytes(BIG5)
    commit(box.project)
    paths = [box.project / name for name in NOT_UTF8_FILES]
    before = [p.read_bytes() for p in paths]

    result = box.run(*flag)

    refused(result)
    assert f"{rel} 不是 UTF-8" in result.stdout
    assert "Traceback" not in result.stderr
    assert [p.read_bytes() for p in paths] == before
    assert git(box.project, "status", "--porcelain") == ""


@pytest.mark.parametrize("args", [(), ("--install",)])
def test_pull_and_install_treat_non_utf8_ignore_as_not_migrated(tmp_path, args):
    box = make_box(tmp_path, False)
    (box.claude / ".gitignore").write_bytes(BIG5)
    commit(box.project)

    result = box.run(*args)

    ok(result)
    assert "Traceback" not in result.stderr
    assert (box.claude / ".gitignore").read_bytes() == BIG5
    assert not (box.project / ".worktreeinclude").exists()
    assert WARN_HEAD not in result.stdout


def test_pull_reports_non_utf8_worktreeinclude(tmp_path):
    box = _migrated_box(tmp_path)
    (box.project / ".worktreeinclude").write_bytes(BIG5)
    commit(box.project)
    before = ignore_text(box)

    result = box.run()

    ok(result)
    assert ".worktreeinclude 不是 UTF-8" in result.stderr
    assert "Traceback" not in result.stderr
    assert (box.project / ".worktreeinclude").read_bytes() == BIG5
    assert ignore_text(box) == before


@pytest.mark.parametrize("args", [(), ("--install",)])
def test_pull_and_install_list_project_files_that_become_ignored(tmp_path, args):
    box = _migrated_box(tmp_path)
    clean = box.run(*args)
    ok(clean)
    assert WARN_HEAD not in clean.stdout
    commit(box.project)
    write(box.claude, {"hooks/later.py": "L\n"})

    result = box.run(*args)

    ok(result)
    assert ".claude/hooks/later.py" in _warned(result.stdout)


def test_pull_without_header_does_not_warn(tmp_path):
    box = make_box(tmp_path, False)
    write(box.claude, {"hooks/later.py": "L\n"})

    result = box.run()

    ok(result)
    assert WARN_HEAD not in result.stdout


def test_ignored_query_failure_is_reported(tmp_path, monkeypatch, capsys):
    box = make_box(tmp_path, True)
    pull = _load_script()
    real = subprocess.run

    def fake(cmd, *a, **k):
        if "check-ignore" in cmd:
            return subprocess.CompletedProcess(cmd, 128, b"", b"boom")
        return real(cmd, *a, **k)

    monkeypatch.setattr(pull.subprocess, "run", fake)

    pull._print_ignored_query(box.project, ["hooks/x.py"])

    out = capsys.readouterr().out
    assert "無法查詢" in out and "boom" in out


def _load_script():
    spec = importlib.util.spec_from_file_location("pull_fw_ignore", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_list_local_changes_includes_skill_project_integration(tmp_path):
    box = make_box(tmp_path, True)
    write(box.claude, {"skills/foo/references/project-integration/new.md": "n\n"})

    result = box.run("--list-local-changes")

    ok(result)
    own = result.stdout.split("自建檔")[1]
    assert "未追蹤  .claude/skills/foo/references/project-integration/new.md" in own


# ---- 框架 skill 內有專案內容時仍更新 ----


NOTE = "skills/foo/references/project-integration/n.md"
STAYS = "保留追蹤、之後拉取不更新的框架 skill: foo"


def _write_ignore_and_untrack(box: Box) -> str:
    """寫清單並走完遷移提交，傳回寫入旗標的輸出。"""
    result = box.run("--write-framework-ignore")
    ok(result)
    git(box.project, "rm", "-rq", "--cached", ".claude")
    git(box.project, "add", ".claude", ".worktreeinclude")
    git(box.project, "commit", "-qm", "untrack")
    return result.stdout


def _tracked_in_foo(box: Box) -> set[str]:
    prefix = ".claude/skills/foo/"
    return {f.removeprefix(prefix) for f in tracked_files(box) if f.startswith(prefix)}


def test_skill_with_only_project_integration_tracked_is_still_updated(tmp_path):
    box = make_box(tmp_path, True)
    write(box.claude, {NOTE: "n\n"})
    commit(box.project)

    output = _write_ignore_and_untrack(box)

    assert STAYS not in output
    assert f"!/{NOTE}" in ignore_text(box).splitlines()
    assert _tracked_in_foo(box) == {"references/project-integration/n.md"}
    ok(box.run())
    assert box.read("skills/foo/SKILL.md") == "foo 2\n"
    assert box.read(NOTE) == "n\n"


def test_skill_with_modified_synced_file_stays_tracked_and_is_named(tmp_path):
    box = make_box(tmp_path, True)
    write(box.claude, {NOTE: "n\n", "skills/foo/scripts/run.py": "mine\n"})
    commit(box.project)

    output = _write_ignore_and_untrack(box)

    assert STAYS in output
    assert "/skills/foo/" not in ignore_text(box)
    assert _tracked_in_foo(box) == {
        "SKILL.md", "scripts/run.py", "references/project-integration/n.md"
    }
    ok(box.run())
    assert box.read("skills/foo/SKILL.md") == "foo\n"
    assert box.read("skills/foo/scripts/run.py") == "mine\n"


# ---- 寫檔失敗要還原 ----


@pytest.mark.parametrize("flag", [("--write-framework-ignore",), ("--track-skill", "foo")])
def test_flag_restores_files_when_write_fails(tmp_path, flag):
    box = _migrated_box(tmp_path)
    include = box.project / ".worktreeinclude"
    ignore = box.claude / ".gitignore"
    ignore.write_text(ignore.read_text("utf-8") + "/stale\n", encoding="utf-8")
    commit(box.project)
    before = (ignore.read_bytes(), include.read_bytes())
    include.chmod(0o444)

    result = box.run(*flag)

    include.chmod(0o644)
    refused(result)
    assert "已停下，未改動任何檔" in result.stdout
    assert "Traceback" not in result.stdout + result.stderr
    assert (ignore.read_bytes(), include.read_bytes()) == before
    assert git(box.project, "status", "--porcelain") == ""


def test_pull_reports_failed_rewrite_on_stderr(tmp_path):
    box = _migrated_box(tmp_path)
    write(box.project, {".worktreeinclude": "# >>> claude-framework（由 sync-pull 產生，不要手改） >>>\n"})
    before = ignore_text(box)

    result = box.run()

    ok(result)
    assert "忽略清單未重寫" in result.stderr
    assert ignore_text(box) == before


def test_install_does_not_rewrite(tmp_path):
    box = _migrated_box(tmp_path)
    write(box.claude, {".gitignore": ignore_text(box) + "/stale\n"})
    commit(box.project)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(box.project), str(clone))

    ok(box.run("--install", project=clone))

    assert git(clone, "status", "--porcelain") == ""


def test_track_skill_keeps_user_lines_outside_block(tmp_path):
    box = _migrated_box(tmp_path)
    include = box.project / ".worktreeinclude"
    user = "/.claude/skills/foo/mine.env\n/skills/foo/x\n"
    include.write_text(include.read_text("utf-8") + user, encoding="utf-8")

    ok(box.run("--track-skill", "foo"))

    assert include.read_text("utf-8").endswith(user)
    assert "/.claude/skills/foo/**" not in include.read_text("utf-8")


# ---- 旗標互斥 ----

NEW_FLAGS = (["--list-local-changes"], ["--write-framework-ignore"], ["--track-skill", "x"])
OLD_FLAGS = (
    ["--audit"], ["--bump"], ["--resolve-done"], ["--confirm-overlay"],
    ["--commit-delta"], ["--install"],
)


@pytest.mark.parametrize("new", NEW_FLAGS)
def test_new_flags_are_exclusive(tmp_path, new):
    box = Box(tmp_path)
    others = [flag for flag in NEW_FLAGS if flag != new] + list(OLD_FLAGS)
    for other in others:
        assert box.run(*new, *other).returncode == 2, other

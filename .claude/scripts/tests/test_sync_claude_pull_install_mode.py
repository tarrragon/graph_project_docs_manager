"""--install 與「框架未納入版控」的一般拉取。

以子行程執行真實腳本；clone 以 GIT_CONFIG_* 的 url.insteadOf 導到本機假上游，不連網。
假上游三版：1.0.0、1.1.0（鎖定版）、1.2.0（最新版）。
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CLAUDE_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = CLAUDE_ROOT / "scripts" / "sync-claude-pull.py"
sys.path.insert(0, str(CLAUDE_ROOT))

from lib.sync_pull_merge import REPO_URL  # noqa: E402

V1 = {
    "VERSION": "1.0.0\n",
    "settings.json": "{}\n",
    "hooks/a.py": "A = 1\n\n\n\n\nTAIL = 1\n",
    "hooks/old.py": "OLD = 1\n",
    "rules/x.md": "v1\n",
    "skills/foo/SKILL.md": "foo\n",
}
V2 = {
    "VERSION": "1.1.0\n",
    "rules/x.md": "v2\n",
    "hooks/a.py": "A = 2\n\n\n\n\nTAIL = 1\n",
    "hooks/new.py": "NEW = 1\n",
    "skills/foo/SKILL.md": "foo 2\n",
    "settings.json": '{"env": {}}\n',
}
V3 = {"VERSION": "1.2.0\n", "rules/x.md": "v3\n"}
IGNORE_ALL = "*\n!.gitignore\n!sync-base.json\n!mine-visible.md\n"


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def write(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def commit(repo: Path, message: str = "c") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message, "--allow-empty")
    return git(repo, "rev-parse", "HEAD")


class Box:
    def __init__(self, tmp_path: Path, extra: dict[str, str] | None = None) -> None:
        self.tmp = tmp_path
        self.upstream = tmp_path / "upstream"
        self.upstream.mkdir()
        git(self.upstream, "init", "-q")
        extra = extra or {}
        self.v1_files = {**V1, **extra}
        write(self.upstream, self.v1_files)
        self.v1 = self._release("v1.0.0")
        write(self.upstream, V2)
        (self.upstream / "hooks/old.py").unlink()
        self.v2 = self._release("v1.1.0")
        write(self.upstream, V3)
        self.v3 = self._release("v1.2.0")
        self.project = tmp_path / "project"
        (self.project / ".claude").mkdir(parents=True)
        git(self.project, "init", "-q")
        write(self.claude, {".gitignore": IGNORE_ALL})

    def _release(self, tag: str) -> str:
        sha = commit(self.upstream)
        git(self.upstream, "tag", tag)
        return sha

    @property
    def claude(self) -> Path:
        return self.project / ".claude"

    def base(self, sha: str | None) -> None:
        if sha:
            write(self.claude, {"sync-base.json": json.dumps({"last_synced_base_sha": sha})})
        commit(self.project)

    def base_sha(self) -> str:
        return json.loads((self.claude / "sync-base.json").read_text())["last_synced_base_sha"]

    def disk(self, files: dict[str, str] | None = None) -> None:
        """磁碟放 1.0.0 框架（不提交，被忽略）。"""
        write(self.claude, self.v1_files if files is None else files)

    def read(self, rel: str) -> str:
        return (self.claude / rel).read_text(encoding="utf-8")

    def version(self) -> str:
        return self.read("VERSION").strip()

    def run(self, *args: str, project: Path | None = None):
        env = {
            **os.environ,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{self.upstream}.insteadOf",
            "GIT_CONFIG_VALUE_0": REPO_URL,
            "SKILL_SYNC_REPO": str(self.tmp / "no-skill-repo"),
            "TMPDIR": str(self.tmp),
        }
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=project or self.project,
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
        )
        result.stdout = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)
        return result

    def snapshot(self) -> dict[str, str]:
        """.claude/ 下每個檔的內容雜湊（略過本機狀態檔）。"""
        return {
            p.relative_to(self.claude).as_posix(): hashlib.sha1(p.read_bytes()).hexdigest()
            for p in sorted(self.claude.rglob("*"))
            if p.is_file() and p.name != ".sync-state.json"
        }


def ok(result) -> None:
    assert result.returncode == 0, result.stdout + result.stderr


def refused(result) -> None:
    assert result.returncode == 1, result.stdout + result.stderr
    assert "成功拉取" not in result.stdout


# ---- 一般拉取：未納入版控 ----


def test_new_clone_with_base_gets_framework(tmp_path):
    box = Box(tmp_path)
    box.base(box.v2)

    result = box.run()

    ok(result)
    assert box.version() == "1.2.0"
    assert box.read("rules/x.md") == "v3\n"
    assert box.base_sha() == box.v3
    assert f"/{box.v3}/scripts/install-framework.py" in result.stdout


def test_clone_after_untracking_gets_framework(tmp_path):
    box = Box(tmp_path)
    (box.claude / ".gitignore").unlink()
    box.disk()
    box.base(box.v1)
    git(box.project, "rm", "-rq", "--cached", ".claude")
    write(box.claude, {".gitignore": IGNORE_ALL})
    commit(box.project)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(box.project), str(clone))

    result = box.run(project=clone)

    ok(result)
    assert (clone / ".claude/VERSION").read_text().strip() == "1.2.0"
    assert (clone / ".claude/.gitignore").read_text() == IGNORE_ALL


def test_old_disk_with_newer_base_is_upgraded(tmp_path):
    box = Box(tmp_path)
    box.disk()
    box.base(box.v3)

    ok(box.run())

    assert box.version() == "1.2.0"
    assert box.read("rules/x.md") == "v3\n"
    assert not (box.claude / "hooks/old.py").exists()


def test_local_change_kept_listed_and_tracked_skill_untouched(tmp_path):
    box = Box(tmp_path)
    box.disk()
    box.base(box.v1)
    write(box.claude, {"hooks/a.py": "A = 1\n\n\n\n\nTAIL = 'mine'\n"})
    write(box.claude, {"skills/foo/SKILL.md": "project own\n"})
    git(box.project, "add", "-f", ".claude/skills/foo/SKILL.md")
    git(box.project, "commit", "-qm", "own skill")

    result = box.run()

    ok(result)
    assert box.read("hooks/a.py") == "A = 2\n\n\n\n\nTAIL = 'mine'\n"
    listed = result.stdout[result.stdout.index("有本地修改") :]
    assert "hooks/a.py" in listed.split("更新 .claude")[0]
    assert box.read("skills/foo/SKILL.md") == "project own\n"
    assert not (box.claude / "hooks/old.py").exists()


@pytest.mark.parametrize("args", [(), ("--install",)])
def test_own_files_stay_and_same_path_is_saved(tmp_path, args):
    box = Box(tmp_path)
    box.disk()
    box.base(box.v2)
    write(
        box.claude,
        {"hooks/mine.py": "M\n", "mine-visible.md": "V\n", "hooks/new.py": "my new\n"},
    )

    ok(box.run(*args))

    assert box.read("hooks/mine.py") == "M\n"
    assert box.read("mine-visible.md") == "V\n"
    assert box.read("hooks/new.py") == "NEW = 1\n"
    assert box.read(".sync-conflicts/hooks/new.py.local") == "my new\n"


def test_earlier_local_copy_is_not_overwritten(tmp_path):
    box = Box(tmp_path)
    box.disk()
    box.base(box.v2)
    write(box.claude, {".sync-conflicts/hooks/new.py.local": "earlier\n", "hooks/new.py": "mine\n"})

    ok(box.run())

    assert box.read(".sync-conflicts/hooks/new.py.local") == "earlier\n"
    assert box.read(".sync-conflicts/hooks/new.py.local.1") == "mine\n"


def test_colliding_pattern_is_renumbered_once(tmp_path):
    upstream_rel = "error-patterns/implementation/PC-001-upstream.md"
    box = Box(tmp_path)
    write(box.upstream, {upstream_rel: "# PC-001 upstream\n"})
    commit(box.upstream)
    mine = "error-patterns/implementation/PC-001-mine.md"
    box.disk()
    write(box.claude, {mine: "# PC-001 mine\n"})
    box.base(box.v1)

    ok(box.run())
    first = box.snapshot()
    commit(box.project)  # 第一次拉取推進了受追蹤的 sync-base.json
    ok(box.run())

    assert box.read(mine) == "# PC-001 mine\n"
    assert not (box.claude / upstream_rel).exists()
    patterns = sorted(p.name for p in (box.claude / "error-patterns").rglob("PC-*"))
    assert patterns == ["PC-001-mine.md", "PC-2-upstream.md"]  # 既有重編格式不補零
    assert box.snapshot().keys() == first.keys()


# ---- 缺檔：053.1 獨立審查的輸入 ----

MANY = {f"rules/many/r{i:02}.md": f"{i}\n" for i in range(60)}


def test_more_than_fifty_files_installed_in_one_run(tmp_path):
    box = Box(tmp_path, MANY)
    box.base(box.v1)

    ok(box.run())

    assert all((box.claude / rel).is_file() for rel in MANY)


def test_partial_framework_with_version_is_completed(tmp_path):
    box = Box(tmp_path, MANY)
    box.base(box.v1)
    box.disk({"VERSION": "1.0.0\n", "rules/many/r00.md": "0\n"})

    ok(box.run())

    assert all((box.claude / rel).is_file() for rel in MANY)


# ---- --install ----


@pytest.mark.parametrize("older_disk", [False, True])
def test_install_uses_locked_version(tmp_path, older_disk):
    box = Box(tmp_path)
    if older_disk:
        box.disk()
    box.base(box.v2)

    ok(box.run("--install"))

    assert box.version() == "1.1.0"
    assert box.read("rules/x.md") == "v2\n"
    assert not (box.claude / "hooks/old.py").exists()
    assert box.base_sha() == box.v2
    assert git(box.project, "status", "--porcelain") == ""
    stamps = {p: p.stat().st_mtime_ns for p in box.claude.rglob("*") if p.is_file()}
    ok(box.run("--install"))
    assert {
        p: p.stat().st_mtime_ns for p in stamps if p.name != ".sync-state.json"
    } == {p: s for p, s in stamps.items() if p.name != ".sync-state.json"}


def test_install_ignores_pin(tmp_path):
    box = Box(tmp_path)
    write(
        box.claude,
        {"sync-base.json": json.dumps({"last_synced_base_sha": box.v2, "pinned_version": "v1.0.0"})},
    )
    commit(box.project)

    ok(box.run("--install"))

    assert box.version() == "1.1.0"


@pytest.mark.parametrize("case", ["missing_commit", "no_base", "no_tag"])
def test_install_refuses_without_changes(tmp_path, case):
    box = Box(tmp_path)
    box.disk()
    if case == "no_tag":
        write(box.claude, {"VERSION": "9.9.9\n"})
    box.base({"missing_commit": "0" * 40, "no_base": None, "no_tag": box.v2}[case])
    before = box.snapshot()

    result = box.run("--install")

    refused(result)
    assert "安裝已中止" in result.stdout
    assert box.snapshot() == before


def test_install_without_version_saves_differing_file(tmp_path):
    box = Box(tmp_path)
    box.base(box.v2)
    box.disk({"rules/x.md": "mine\n"})

    ok(box.run("--install"))

    assert box.read("rules/x.md") == "v2\n"
    assert box.read(".sync-conflicts/rules/x.md.local") == "mine\n"


def test_install_conflict_exits_one_without_base_changes(tmp_path):
    box = Box(tmp_path)
    box.disk()
    box.base(box.v2)
    write(box.claude, {"rules/x.md": "mine\n"})

    result = box.run("--install")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "<<<<<<<" in box.read("rules/x.md")
    assert box.version() == "1.1.0"
    assert box.base_sha() == box.v2
    state = box.claude / ".sync-state.json"
    assert not state.exists() or "pending_base_sha" not in state.read_text()


@pytest.mark.parametrize("blocked", ["hooks/new.py", "rules/x.md", "settings.json"])
def test_write_failure_keeps_old_version(tmp_path, blocked):
    box = Box(tmp_path)
    box.disk()
    box.base(box.v2)
    # 佔住原子寫入的暫存檔名；空目錄佔在目標位置會被移除
    (box.claude / f"{blocked}.sync-tmp").mkdir(parents=True)

    result = box.run("--install")

    refused(result)
    assert "拉取失敗：寫入" in result.stdout
    assert blocked in result.stdout
    assert "Traceback" not in result.stderr
    assert box.version() == "1.0.0"


def test_link_in_write_scope_stops_before_writing(tmp_path):
    box = Box(tmp_path)
    box.disk()
    box.base(box.v2)
    outside = tmp_path / "outside.py"
    outside.write_text("outside\n")
    (box.claude / "hooks/a.py").unlink()
    (box.claude / "hooks/a.py").symlink_to(outside)
    before = box.snapshot()

    result = box.run("--install")

    refused(result)
    assert "連結" in result.stdout
    assert box.snapshot() == before
    assert outside.read_text() == "outside\n"


# ---- 對照與旗標 ----


def _tracked(box: Box) -> None:
    (box.claude / ".gitignore").unlink()
    box.disk()
    box.base(box.v1)


def test_tracked_project_pulls_as_before(tmp_path):
    box = Box(tmp_path)
    _tracked(box)

    result = box.run()

    ok(result)
    assert box.version() == "1.2.0"
    assert box.base_sha() == box.v3
    assert "install-framework.py" not in result.stdout


def test_only_version_untracked_is_still_tracked(tmp_path):
    box = Box(tmp_path)
    _tracked(box)
    git(box.project, "rm", "-q", "--cached", ".claude/VERSION")
    git(box.project, "commit", "-qm", "untrack version")

    result = box.run()

    ok(result)
    assert "install-framework.py" not in result.stdout


PATTERN = "error-patterns/process-compliance/PC-900-waiting.md"


def _tracked_pattern(tmp_path: Path, preserve: bool) -> Box:
    """框架未納入版控，但追蹤了一個上游已收錄同路徑檔的 error-pattern。"""
    box = Box(tmp_path, {PATTERN: "upstream\n"})
    box.disk()
    write(box.claude, {PATTERN: "local\n"})
    git(box.project, "add", "-f", f".claude/{PATTERN}")
    if preserve:
        write(box.claude, {"sync-preserve.yaml": f"preserve:\n  - {PATTERN}\n"})
        git(box.project, "add", "-f", ".claude/sync-preserve.yaml")
    box.base(box.v1)
    write(box.claude, {"hooks/mine.py": "M\n"})
    return box


def test_preserved_tracked_pattern_keeps_project_untracked(tmp_path):
    box = _tracked_pattern(tmp_path, preserve=True)

    result = box.run()

    ok(result)
    assert box.version() == "1.2.0"
    assert box.read("hooks/mine.py") == "M\n"
    assert box.read(PATTERN) == "local\n"
    assert "install-framework.py" in result.stdout


@pytest.mark.parametrize("version_ignored", [False, True])
def test_unlisted_tracked_pattern_is_mixed(tmp_path, version_ignored):
    box = _tracked_pattern(tmp_path, preserve=False)
    if not version_ignored:
        write(box.claude, {".gitignore": IGNORE_ALL + "!VERSION\n"})
        git(box.project, "add", ".claude/.gitignore")
        git(box.project, "commit", "-qm", "VERSION 不忽略也不追蹤")

    result = box.run("--install")

    refused(result)
    assert "不支援這種混用" in result.stdout


def test_only_version_untracked_with_preserve_list_is_tracked(tmp_path):
    box = Box(tmp_path)
    write(box.claude, {"sync-preserve.yaml": "preserve:\n  - hooks/a.py\n"})
    _tracked(box)
    git(box.project, "rm", "-q", "--cached", ".claude/VERSION")
    git(box.project, "commit", "-qm", "untrack version")

    result = box.run("--install")

    refused(result)
    assert "框架已納入這個專案的版控" in result.stdout


# ---- 混用：VERSION 被忽略，卻仍追蹤框架檔 ----


def _mixed(tmp_path: Path, base: str | None = "v3", pin: bool = False) -> Box:
    box = Box(tmp_path)
    box.disk()
    git(box.project, "add", "-f", ".claude/settings.json")
    state = {}
    if base:
        state["last_synced_base_sha"] = getattr(box, base)
    if pin:
        state["pinned_version"] = "latest"
    write(box.claude, {"sync-base.json": json.dumps(state)})
    box.base(None)
    write(box.claude, {"hooks/mine.py": "M\n"})
    return box


def _stopped(box: Box, result, before: dict[str, str]) -> None:
    refused(result)
    assert "不支援這種混用" in result.stdout
    assert ".claude/settings.json" in result.stdout
    assert "處置一" in result.stdout and "處置二" in result.stdout
    assert box.snapshot() == before


@pytest.mark.parametrize(
    "base, args",
    [
        ("v3", ()),  # 改前：停在舊版仍印成功
        (None, ("--confirm-overlay",)),  # 改前：刪掉未提交的自建檔
        ("v2", ("--install",)),
        ("v3", ("--bump", "v1.1.0")),
    ],
)
def test_mixed_tracking_stops_before_writing(tmp_path, base, args):
    box = _mixed(tmp_path, base, pin=True)
    before = box.snapshot()

    _stopped(box, box.run(*args), before)


def _printed_commands(stdout: str, marker: str) -> list[str]:
    """marker 之後連續的四格縮排命令行。"""
    lines = stdout[stdout.index(marker) :].splitlines()[1:]
    commands = []
    for line in lines:
        if not line.startswith("    "):
            break
        commands.append(line.strip())
    return commands


def _follow(box: Box, stdout: str, marker: str) -> None:
    for command in _printed_commands(stdout, marker):
        subprocess.run(
            command,
            shell=True,
            cwd=box.project,
            check=True,
            env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"},
        )


@pytest.mark.parametrize("marker", ["處置一", "處置二"])
def test_mixed_tracking_remedy_then_pull_passes(tmp_path, marker):
    box = _mixed(tmp_path, "v1")
    _follow(box, box.run().stdout, marker)

    ok(box.run())

    assert box.version() == "1.2.0"
    assert box.read("hooks/mine.py") == "M\n"


@pytest.mark.parametrize("marker", ["處置一", "處置二"])
def test_whole_claude_ignored_but_force_added_is_actionable(tmp_path, marker):
    """.claude/ 整個忽略、框架檔 git add -f、只漏 VERSION；觸發檔超過清單上限。"""
    box = Box(tmp_path, MANY)
    (box.claude / ".gitignore").unlink()
    write(box.project, {".gitignore": ".claude/\n"})
    box.disk()
    git(box.project, "add", "-f", ".claude")
    git(box.project, "rm", "-q", "--cached", ".claude/VERSION")
    write(box.claude, {"sync-base.json": json.dumps({"last_synced_base_sha": box.v1})})
    git(box.project, "add", "-f", ".claude/sync-base.json")
    git(box.project, "commit", "-qam", "setup")
    before = box.snapshot()

    result = box.run()

    refused(result)
    # 扣掉 VERSION、目標版本已移除的 hooks/old.py、專案可自行追蹤的 skills/
    total = len(box.v1_files) - 3
    assert f"下列 {total} 個框架檔" in result.stdout
    assert f"另有 {total - 50} 個" in result.stdout
    assert box.snapshot() == before

    _follow(box, result.stdout, marker)
    ok(box.run())
    assert box.version() == "1.2.0"


def test_fully_tracked_with_preserve_list_is_tracked(tmp_path):
    box = Box(tmp_path)
    write(box.claude, {"sync-preserve.yaml": "preserve:\n  - hooks/a.py\n"})
    _tracked(box)

    result = box.run("--install")

    refused(result)
    assert "框架已納入這個專案的版控" in result.stdout


# ---- 混用：VERSION 未追蹤也未被忽略，磁碟另有未追蹤的框架檔 ----

VERSION_NOT_IGNORED = IGNORE_ALL + "!VERSION\n"


def _not_ignored(tmp_path: Path, disk: str, base: str | None) -> Box:
    box = Box(tmp_path)
    write(box.claude, {".gitignore": VERSION_NOT_IGNORED})
    box.disk()
    if disk == "v2":
        write(box.claude, V2)
        (box.claude / "hooks/old.py").unlink()
    git(box.project, "add", "-f", ".claude/settings.json", ".claude/.gitignore")
    if base:
        write(box.claude, {"sync-base.json": json.dumps({"last_synced_base_sha": getattr(box, base)})})
        git(box.project, "add", "-f", ".claude/sync-base.json")
    git(box.project, "commit", "-qm", "setup")
    write(box.claude, {"hooks/mine.py": "M\n"})
    return box


@pytest.mark.parametrize(
    "disk, base, args",
    [
        ("v2", "v3", ()),  # 改前：停在舊版仍印成功
        ("v1", None, ("--confirm-overlay",)),  # 改前：刪掉未提交的自建檔
    ],
)
def test_not_ignored_mixed_tracking_stops(tmp_path, disk, base, args):
    box = _not_ignored(tmp_path, disk, base)
    before = box.snapshot()

    result = box.run(*args)

    _stopped(box, result, before)
    assert "沒有追蹤" in result.stdout and "被 git 忽略" not in result.stdout
    assert "處置三" in result.stdout


@pytest.mark.parametrize("marker", ["處置一", "處置二"])
def test_not_ignored_remedy_then_pull_passes(tmp_path, marker):
    box = _not_ignored(tmp_path, "v1", "v1")
    _follow(box, box.run().stdout, marker)

    ok(box.run())

    assert box.version() == "1.2.0"
    assert box.read("hooks/mine.py") == "M\n"


def _only_version_untracked(tmp_path: Path) -> Box:
    box = Box(tmp_path)
    (box.claude / ".gitignore").unlink()
    box.disk()
    git(box.project, "add", "-A")
    git(box.project, "rm", "-q", "--cached", ".claude/VERSION")
    write(box.claude, {"sync-base.json": json.dumps({"last_synced_base_sha": box.v1})})
    git(box.project, "add", ".claude/sync-base.json")
    git(box.project, "commit", "-qm", "setup")
    return box


def test_only_version_untracked_is_not_mixed(tmp_path):
    box = _only_version_untracked(tmp_path)

    result = box.run()

    ok(result)
    assert "不支援這種混用" not in result.stdout


def test_uncommitted_new_framework_file_stops_and_add_remedy_passes(tmp_path):
    """漏追蹤 VERSION，且上次拉取新增的框架檔還沒提交。"""
    box = _only_version_untracked(tmp_path)
    git(box.project, "rm", "-q", "--cached", ".claude/hooks/a.py")
    git(box.project, "commit", "-qm", "a.py 尚未提交")
    before = box.snapshot()

    result = box.run()

    refused(result)
    assert box.snapshot() == before
    assert ".claude/hooks/a.py" in result.stdout

    _follow(box, result.stdout, "處置三")
    ok(box.run())
    assert box.version() == "1.2.0"


def test_new_clone_without_untracked_framework_files_is_not_mixed(tmp_path):
    box = _only_version_untracked(tmp_path)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(box.project), str(clone))

    result = box.run(project=clone)

    assert "不支援這種混用" not in result.stdout


def test_install_refused_on_tracked_project(tmp_path):
    box = Box(tmp_path)
    _tracked(box)
    before = box.snapshot()

    result = box.run("--install")

    refused(result)
    assert "框架已納入這個專案的版控" in result.stdout
    assert box.snapshot() == before


@pytest.mark.parametrize(
    "other",
    [["--audit"], ["--bump"], ["--resolve-done"], ["--confirm-overlay"], ["--commit-delta"]],
)
def test_install_rejects_other_modes(tmp_path, other):
    box = Box(tmp_path)

    result = box.run("--install", *other)

    assert result.returncode == 2, result.stdout + result.stderr


def test_audit_without_version_does_not_list_missing(tmp_path):
    box = Box(tmp_path)
    box.base(box.v2)
    worktree = tmp_path / "wt"
    git(box.project, "worktree", "add", "-q", str(worktree))

    result = box.run("--audit", project=worktree)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "這個 checkout 沒有安裝框架，不做稽核。" in result.stdout
    assert "本地缺漏" not in result.stdout


# ---- 審查後修正 ----


def release(box: Box, files: dict[str, str], remove: tuple[str, ...] = ()) -> str:
    """假上游再發一版 1.3.0。"""
    for rel in remove:
        (box.upstream / rel).unlink()
    write(box.upstream, {"VERSION": "1.3.0\n", **files})
    return box._release("v1.3.0")


def disk_v3(box: Box) -> None:
    """磁碟放 1.2.0 框架並以它為基準點。"""
    box.disk()
    write(box.claude, {**V2, **V3})
    (box.claude / "hooks/old.py").unlink()
    box.base(box.v3)


def output(result) -> str:
    return result.stdout + result.stderr


def test_tracked_project_overlay_keeps_deletion_without_install_hint(tmp_path):
    box = Box(tmp_path)
    (box.claude / ".gitignore").unlink()
    box.disk()
    box.base(None)
    git(box.project, "rm", "-q", ".claude/hooks/a.py")
    git(box.project, "commit", "-qm", "刻意刪除")
    write(box.claude, {"hooks/mine.py": "M\n"})

    result = box.run("--confirm-overlay")

    ok(result)
    assert box.base_sha() == box.v3
    assert "install-framework.py" not in result.stdout


def test_local_copy_survives_later_conflict(tmp_path):
    box = Box(tmp_path)
    box.disk()
    box.base(box.v2)
    write(box.claude, {"hooks/new.py": "my new\n"})
    ok(box.run("--install"))
    write(box.claude, {"hooks/new.py": "mine again\n"})
    release(box, {"hooks/new.py": "NEW = 2\n"})

    box.run()

    assert box.read(".sync-conflicts/hooks/new.py.local") == "my new\n"


def test_text_conflict_fails_until_markers_are_resolved(tmp_path):
    box = Box(tmp_path)
    disk_v3(box)
    write(box.claude, {"rules/x.md": "mine\n"})
    release(box, {"rules/x.md": "v4\n"})

    for _ in range(2):
        result = box.run()
        refused(result)
        assert "rules/x.md" in result.stdout
        assert "無衝突" not in result.stdout
        assert box.base_sha() == box.v3
        assert box.version() == "1.3.0"


def test_install_conflict_fails(tmp_path):
    box = Box(tmp_path)
    disk_v3(box)
    write(box.claude, {"rules/x.md": "mine\n"})
    v4 = release(box, {"rules/x.md": "v4\n"})
    write(box.claude, {"sync-base.json": json.dumps({"last_synced_base_sha": v4})})
    commit(box.project)

    refused(box.run("--install"))


@pytest.mark.parametrize("old, new", [("rules/bin.dat", "rules/bin.dat"), ("rules/case.md", "rules/CASE.md")])
def test_markerless_conflict_keeps_local_and_stays_visible(tmp_path, old, new):
    content = "a\x00" if old.endswith(".dat") else ""
    box = Box(tmp_path, {old: content + "v1\n"})
    disk_v3(box)
    write(box.claude, {old: content + "mine\n"})
    if old != new:
        git(box.upstream, "mv", old, new)
    release(box, {new: content + "v4\n"})

    result = box.run()

    refused(result)
    assert box.base_sha() == box.v3
    assert box.read(old) == content + "mine\n"
    assert box.read(f".sync-conflicts/{new}.upstream") == content + "v4\n"
    assert "檔內沒有標記" in result.stdout
    assert f".claude/.sync-conflicts/{new}.upstream" in result.stdout

    again = box.run()
    ok(again)
    assert f"{new}.upstream" in output(again)
    assert f"* {new}" in again.stdout


SHAPES = {"rules/shape": "file\n", "rules/dir/in.md": "in\n"}


def _reshape(box: Box) -> None:
    (box.upstream / "rules/shape").unlink()
    (box.upstream / "rules/dir/in.md").unlink()
    (box.upstream / "rules/dir").rmdir()
    release(box, {"rules/shape/in.md": "nested\n", "rules/dir": "flat\n"})


def test_file_and_directory_swaps_apply(tmp_path):
    box = Box(tmp_path, SHAPES)
    disk_v3(box)
    _reshape(box)

    ok(box.run())

    assert box.read("rules/shape/in.md") == "nested\n"
    assert box.read("rules/dir") == "flat\n"


@pytest.mark.parametrize(
    "rel, blocker",
    [("rules/dir/own.md", "rules/dir/own.md"), ("rules/shape", "rules/shape")],
)
def test_swap_blocked_by_local_content_stops_before_writing(tmp_path, rel, blocker):
    box = Box(tmp_path, SHAPES)
    disk_v3(box)
    write(box.claude, {rel: "mine\n"})
    _reshape(box)
    before = box.snapshot()

    result = box.run()

    refused(result)
    assert f".claude/{blocker}" in result.stdout
    assert box.snapshot() == before


def _ignored_framework(tmp_path: Path, base: str | None) -> Box:
    """VERSION 有追蹤，settings.json 被忽略。"""
    box = Box(tmp_path)
    write(box.claude, {".gitignore": "settings.json\nmine-ignored\n"})
    box.disk()
    box.base(getattr(box, base) if base else None)
    write(box.claude, {"hooks/mine.py": "M\n"})
    return box


@pytest.mark.parametrize("base, args", [("v3", ()), (None, ("--confirm-overlay",))])
def test_ignored_framework_file_with_tracked_version_stops(tmp_path, base, args):
    box = _ignored_framework(tmp_path, base)
    before = box.snapshot()

    result = box.run(*args)

    refused(result)
    assert ".claude/settings.json" in result.stdout and "被 git 忽略" in result.stdout
    assert "sync-preserve" not in result.stdout
    assert box.snapshot() == before


@pytest.mark.parametrize("marker", ["處置一", "處置二"])
def test_ignored_framework_remedy_then_pull_passes(tmp_path, marker):
    box = _ignored_framework(tmp_path, "v1")
    _follow(box, box.run().stdout, marker)

    ok(box.run())

    assert box.version() == "1.2.0"
    assert box.read("hooks/mine.py") == "M\n"


def test_uncommitted_unignored_new_file_does_not_stop(tmp_path):
    box = Box(tmp_path)
    (box.claude / ".gitignore").unlink()
    box.disk()
    box.base(box.v1)
    ok(box.run())
    write(box.claude, {"sync-base.json": json.dumps({"last_synced_base_sha": box.v3})})
    git(box.project, "add", "-u")
    git(box.project, "commit", "-qm", "新檔尚未提交")

    ok(box.run())


def test_tracked_file_differing_only_in_case_is_not_touched(tmp_path):
    box = Box(tmp_path)
    box.disk({k: v for k, v in V1.items() if not k.startswith("skills/")})
    write(box.claude, {"skills/foo/skill.md": "mine\n"})
    git(box.project, "add", "-f", ".claude/skills/foo/skill.md")
    box.base(box.v1)

    ok(box.run())

    assert box.read("skills/foo/skill.md") == "mine\n"


def test_case_variant_tracked_framework_file_is_mixed(tmp_path):
    box = Box(tmp_path)
    box.disk({k: v for k, v in V1.items() if k != "settings.json"})
    write(box.claude, {"Settings.json": "{}\n"})
    git(box.project, "add", "-f", ".claude/Settings.json")
    box.base(box.v1)

    result = box.run()

    refused(result)
    assert "不支援這種混用" in result.stdout


# ---- 複驗後修正 ----


def test_file_to_directory_when_old_file_already_gone(tmp_path):
    box = Box(tmp_path, SHAPES)
    disk_v3(box)
    (box.claude / "rules/shape").unlink()
    _reshape(box)

    ok(box.run())

    assert box.read("rules/shape/in.md") == "nested\n"


@pytest.mark.parametrize("args", [(), ("--install",)])
def test_swap_rerun_after_later_write_failure(tmp_path, args):
    box = Box(tmp_path, SHAPES)
    disk_v3(box)
    write(box.upstream, {"rules/x.md": "v4\n"})
    _reshape(box)
    if args:
        v4 = git(box.upstream, "rev-parse", "HEAD")
        write(box.claude, {"sync-base.json": json.dumps({"last_synced_base_sha": v4})})
        commit(box.project)
    (box.claude / "rules/x.md.sync-tmp").mkdir()
    refused(box.run(*args))
    (box.claude / "rules/x.md.sync-tmp").rmdir()

    ok(box.run(*args))

    assert box.version() == "1.3.0"
    assert box.read("rules/shape/in.md") == "nested\n"
    assert box.read("rules/dir") == "flat\n"


def test_directory_to_file_with_only_empty_directories_left(tmp_path):
    box = Box(tmp_path, SHAPES)
    disk_v3(box)
    (box.claude / "rules/dir/in.md").unlink()
    (box.claude / "rules/dir/empty/deeper").mkdir(parents=True)
    _reshape(box)

    ok(box.run())

    assert box.read("rules/dir") == "flat\n"


def test_empty_directory_outside_sync_scope_is_kept(tmp_path):
    box = Box(tmp_path)
    disk_v3(box)
    outside = tmp_path / "outside"
    shutil.move(box.claude / "rules", outside)
    (outside / "x.md").unlink()
    (outside / "x.md").mkdir()
    (box.claude / "rules").symlink_to(outside)
    write(box.claude, {"sync-preserve.yaml": "preserve:\n  - rules\n"})

    box.run()

    assert (outside / "x.md").is_dir()


def _linked_rules(tmp_path: Path, ignore: str) -> Box:
    """整套納入版控，rules/ 是受追蹤的連結。"""
    box = Box(tmp_path)
    write(box.claude, {".gitignore": ignore})
    box.disk({k: v for k, v in V1.items() if not k.startswith("rules/")})
    write(box.project, {"shared/x.md": "v1\n"})
    (box.claude / "rules").symlink_to("../shared")
    box.base(box.v1)
    return box


def test_ignored_file_detected_when_a_folder_is_linked(tmp_path):
    box = _linked_rules(tmp_path, "settings.json\n")
    before = box.snapshot()

    result = box.run()

    refused(result)
    assert "被 git 忽略" in result.stdout and ".claude/settings.json" in result.stdout
    assert box.snapshot() == before


def test_linked_folder_in_fully_tracked_project_does_not_stop(tmp_path):
    box = _linked_rules(tmp_path, "")

    result = box.run()

    assert "不支援這種混用" not in result.stdout
    assert "check-ignore" not in result.stdout


def _submodule_hooks(tmp_path: Path, ignore: str) -> Box:
    """整套納入版控，hooks/ 是 git 子模組；上游之後只改 rules/x.md。"""
    box = Box(tmp_path)
    write(box.claude, {".gitignore": ignore})
    box.disk()
    write(box.claude, {**V2, **V3})
    (box.claude / "hooks/old.py").unlink()
    sub = tmp_path / "sub"
    shutil.move(box.claude / "hooks", sub)
    git(sub, "init", "-q")
    commit(sub)
    git(
        box.project, "-c", "protocol.file.allow=always",
        "submodule", "add", "-q", str(sub), ".claude/hooks",
    )
    box.base(box.v3)
    release(box, {"rules/x.md": "v4\n"})
    return box


def test_submodule_folder_in_tracked_project_pulls(tmp_path):
    box = _submodule_hooks(tmp_path, "")

    ok(box.run())

    assert box.version() == "1.3.0"
    assert box.read("rules/x.md") == "v4\n"


def test_ignored_file_beside_submodule_still_stops(tmp_path):
    box = _submodule_hooks(tmp_path, "settings.json\n")

    result = box.run()

    refused(result)
    assert "被 git 忽略" in result.stdout and ".claude/settings.json" in result.stdout


def test_check_ignore_failure_stops(tmp_path, monkeypatch):
    import lib.sync_pull_install as install

    box = Box(tmp_path)
    (box.claude / ".gitignore").unlink()
    box.disk()
    git(box.project, "add", "-f", ".claude/VERSION")
    real = subprocess.run

    def failing(command, **kwargs):
        if "check-ignore" in command:
            return subprocess.CompletedProcess(command, 128, b"", b"fatal: boom")
        return real(command, **kwargs)

    monkeypatch.setattr(install.subprocess, "run", failing)

    with pytest.raises(install.InstallRefused, match="boom"):
        install.mixed_tracking(box.project, ["VERSION", "settings.json"], set())


def test_remedy_one_passes_when_version_is_preserved(tmp_path):
    box = _ignored_framework(tmp_path, "v1")
    preserve = box.claude / "sync-preserve.yaml"
    write(box.claude, {"sync-preserve.yaml": "preserve:\n  - VERSION\n"})
    stopped = box.run()
    assert "先從 .claude/sync-preserve.yaml 移除 VERSION" in stopped.stdout
    preserve.unlink()

    _follow(box, stopped.stdout, "處置一")

    ok(box.run())
    assert box.version() == "1.2.0"


def test_delta_writes_settings_then_version_last(tmp_path, monkeypatch):
    import lib.sync_pull_merge as merge

    box = Box(tmp_path, {"skills/zz.md": "1\n"})
    write(box.upstream, {"skills/zz.md": "2\n"})
    commit(box.upstream)
    box.disk()
    written: list[str] = []
    real = merge._atomic_write

    def record(target, content, log):
        written.append(target.relative_to(box.claude).as_posix())
        real(target, content, log)

    monkeypatch.setattr(merge, "_atomic_write", record)

    merge.apply_upstream_delta(box.project, box.upstream, box.v1)

    assert written[-2:] == ["settings.json", "VERSION"]

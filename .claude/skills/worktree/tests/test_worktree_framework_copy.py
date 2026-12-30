"""
框架不進版控的專案：worktree create 帶入框架檔，移除前找出改過或新增的框架檔。

以 tmp_path 建真實 git repo 與 linked worktree；忽略清單由 lib.framework_gitignore 產生。
"""

import importlib.util
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import cleanup_command  # noqa: E402
import framework_copy  # noqa: E402
import ignored_loss  # noqa: E402
import worktree_manager  # noqa: E402
from lib.framework_gitignore import ignore_lines, worktreeinclude_text  # noqa: E402

TICKET = "0.1.1-W9-001"
BRANCH = "feat/" + TICKET
FRAMEWORK = [
    "VERSION", "hooks/a.py", "hooks/b.py", "references/r.md", "rules/core/q.md",
]
LOCAL_ONLY = ["hooks/.venv/lib.py", "hook-logs/x/y.log", "hooks/__pycache__/a.pyc"]
CHANGED = ".claude/hooks/a.py"
ADDED = ".claude/hooks/新增檢查.py"
PATHS = [
    ("merged", ["--merged"], 0),
    ("if-removable", [TICKET, "--if-removable"], 0),
    ("exact", [TICKET], 1),
    ("exact-force", [TICKET, "--force"], 1),
]


def _git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout


def _write(root, rel, content="v\n"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


class _Project:
    def __init__(self, tmp_path, tracked):
        self.root = tmp_path / "main"
        self.wt = tmp_path / "wt"
        self.root.mkdir()
        _git(self.root, "init", "-b", "main")
        for rel in FRAMEWORK + LOCAL_ONLY:
            _write(self.root, ".claude/" + rel, rel + "\n")
        _write(self.root, "a.txt")
        entries = ["VERSION", "hooks/", "references/", "rules/"]
        _write(self.root, ".worktreeinclude", worktreeinclude_text("", entries))
        if not tracked:
            lines = ignore_lines("1.0.0", entries, set())
            _write(self.root, ".claude/.gitignore", "\n".join(lines + ["hook-logs/"]) + "\n")
        else:
            _write(self.root, ".claude/.gitignore", "hook-logs/\n.venv/\n__pycache__/\n")
        _git(self.root, "add", ".")
        _git(self.root, "commit", "-m", "init")

    def create(self):
        return worktree_manager._cmd_create_validate_and_execute(TICKET, BRANCH, str(self.wt), "main")

    def platform_worktree(self):
        """平台建立的 worktree：框架檔帶入但沒有複製紀錄。"""
        _git(self.root, "worktree", "add", "-b", BRANCH, str(self.wt), "main")
        for rel in FRAMEWORK:
            _write(self.wt, ".claude/" + rel, rel + "\n")

    def deliver(self):
        _write(self.wt, "work.txt")
        _git(self.wt, "add", "work.txt")
        _git(self.wt, "commit", "-m", "work")
        _git(self.root, "merge", "--no-ff", "-m", "merge", BRANCH)

    def edit(self):
        _write(self.wt, CHANGED, "local edit\n")
        _write(self.wt, ADDED, "new hook\n")

    def findings(self):
        return ignored_loss.removal_findings(str(self.wt), str(self.root))


@pytest.fixture
def make_project(tmp_path, monkeypatch):
    def make(tracked=False):
        project = _Project(tmp_path, tracked)
        monkeypatch.chdir(project.root)
        monkeypatch.setattr(worktree_manager, "get_project_root", lambda: str(project.root))
        monkeypatch.setattr(worktree_manager, "_merge_blocked_by_branches", lambda *a: True)
        # 清理端的日誌根指向 repo 之外，避免日誌讓主 checkout 變髒
        monkeypatch.setattr(cleanup_command, "get_project_root", lambda: str(tmp_path / "logroot"))
        monkeypatch.setattr(cleanup_command, "resolve_main_checkout_root", lambda root: str(project.root))
        monkeypatch.setattr(cleanup_command, "_query_ticket_status", lambda t: "completed")
        return project
    return make


def _cleanup(monkeypatch, project, flags):
    monkeypatch.setattr(worktree_manager, "get_project_root", lambda: str(project.root.parent / "logroot"))
    monkeypatch.setattr(sys, "argv", ["worktree_manager.py", "cleanup", *flags])
    return worktree_manager.main()


def _blocked(findings):
    return [name for item in findings.blockers for name in item.files]


class TestCreate:
    def test_untracked_framework_is_copied_without_local_products(self, make_project, capsys):
        project = make_project()
        assert project.create() == 0
        for rel in FRAMEWORK:
            assert (project.wt / ".claude" / rel).is_file(), rel
        for rel in LOCAL_ONLY:
            assert not (project.wt / ".claude" / rel).exists(), rel
        assert _git(project.wt, "status", "--porcelain") == ""
        assert "已帶入框架 {} 檔".format(len(FRAMEWORK)) in capsys.readouterr().out

    def test_tracked_framework_is_not_copied(self, make_project, capsys):
        project = make_project(tracked=True)
        assert framework_copy.copy_framework(str(project.root), str(project.wt)) is None
        assert project.create() == 0
        assert "已帶入框架" not in capsys.readouterr().out

    def test_missing_worktreeinclude_warns_and_succeeds(self, make_project, capsys):
        project = make_project()
        (project.root / ".worktreeinclude").unlink()
        assert project.create() == 0
        out = capsys.readouterr().out
        assert "[WARNING]" in out and ".worktreeinclude" in out
        assert project.wt.is_dir()


@pytest.mark.parametrize("name, flags, blocked_code", PATHS, ids=[p[0] for p in PATHS])
class TestEveryCleanupPath:
    def test_modified_and_new_files_block(self, make_project, monkeypatch, capsys, name, flags, blocked_code):
        project = make_project()
        project.create()
        project.deliver()
        project.edit()
        capsys.readouterr()
        assert _cleanup(monkeypatch, project, flags) == blocked_code
        out = capsys.readouterr().out
        assert project.wt.is_dir()
        assert CHANGED in out and ADDED in out
        assert "個框架檔有本地修改" in out

    def test_unmodified_is_removed_after_main_upgrade(
            self, make_project, monkeypatch, capsys, name, flags, blocked_code):
        project = make_project()
        project.create()
        project.deliver()
        _write(project.root, ".claude/rules/core/q.md", "upgraded\n")
        assert _cleanup(monkeypatch, project, flags) == 0
        assert not project.wt.exists()

    def test_tracked_framework_is_removed(
            self, make_project, monkeypatch, capsys, name, flags, blocked_code):
        project = make_project(tracked=True)
        project.create()
        project.deliver()
        assert _cleanup(monkeypatch, project, flags) == 0
        assert not project.wt.exists()


def test_discard_ignored_removes_modified_framework(make_project, monkeypatch, capsys):
    project = make_project()
    project.create()
    project.deliver()
    project.edit()
    assert _cleanup(monkeypatch, project, [TICKET, "--discard-ignored"]) == 0
    assert not project.wt.exists()


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root 不受權限限制")
@pytest.mark.parametrize("flags, code", [([TICKET, "--if-removable"], 0), ([TICKET, "--discard-ignored"], 1)])
def test_unreadable_framework_file_is_never_removed(make_project, monkeypatch, capsys, flags, code):
    project = make_project()
    project.create()
    project.deliver()
    target = project.wt / CHANGED
    target.chmod(0)
    capsys.readouterr()
    try:
        assert _cleanup(monkeypatch, project, flags) == code
    finally:
        target.chmod(0o644)
    assert project.wt.is_dir()
    assert "讀不到被忽略的檔" in capsys.readouterr().out


def _load_hook(name):
    path = Path(__file__).parent.parent / "hooks" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_guard_d_and_zombie_hook_keep_modified_framework(make_project):
    project = make_project()
    project.create()
    project.edit()
    guard = _load_hook("worktree-remove-deliverable-check-hook")
    zombie = _load_hook("worktree-zombie-cleanup-hook")
    message = guard._guard_d(str(project.wt), BRANCH, logging.getLogger("t"))
    reason = zombie.check_losses(project.root, project.wt)[0]
    for text in (message, reason):
        assert "個框架檔有本地修改" in text and CHANGED in text and ADDED in text


class TestPlatformWorktree:
    def test_unmodified_has_no_blocker(self, make_project):
        project = make_project()
        project.platform_worktree()
        assert project.findings().blockers == []

    def test_modified_file_is_listed_with_note(self, make_project):
        project = make_project()
        project.platform_worktree()
        _write(project.wt, CHANGED, "local edit\n")
        findings = project.findings()
        assert _blocked(findings) == [CHANGED]
        assert "沒有複製紀錄" in findings.blockers[0].label

    def test_corrupt_record_falls_back_to_main(self, make_project, capsys):
        project = make_project()
        project.create()
        git_dir = _git(project.wt, "rev-parse", "--absolute-git-dir").strip()
        (Path(git_dir) / framework_copy.COPY_RECORD_NAME).write_text("{", encoding="utf-8")
        assert project.findings().blockers == []
        _write(project.wt, CHANGED, "local edit\n")
        assert _blocked(project.findings()) == [CHANGED]


TOOL_PRODUCTS = [
    "hooks/.venv/lib.py", "hooks/__pycache__/a.pyc", "hooks/.pytest_cache/v/x",
    "hooks/pkg.egg-info/PKG-INFO", "hook-logs/x/y.log",
]


def _without_include(make_project):
    """專案沒有 .worktreeinclude，框架檔由人自行放進 worktree；另有本機工具產物。"""
    project = make_project()
    (project.root / ".worktreeinclude").unlink()
    project.platform_worktree()
    for rel in TOOL_PRODUCTS:
        _write(project.wt, ".claude/" + rel)
    project.deliver()
    return project


class TestWithoutInclude:
    @pytest.mark.parametrize("name, flags, blocked_code", PATHS, ids=[p[0] for p in PATHS])
    def test_unmodified_is_removed(self, make_project, monkeypatch, name, flags, blocked_code):
        project = _without_include(make_project)
        assert _cleanup(monkeypatch, project, flags) == 0
        assert not project.wt.exists()

    def test_modified_is_listed_and_discardable(self, make_project, monkeypatch, capsys):
        project = _without_include(make_project)
        _write(project.wt, CHANGED, "local edit\n")
        capsys.readouterr()
        assert _cleanup(monkeypatch, project, [TICKET]) == 1
        out = capsys.readouterr().out
        assert CHANGED in out and "1 個框架檔有本地修改" in out
        assert project.wt.is_dir()
        assert _cleanup(monkeypatch, project, [TICKET, "--discard-ignored"]) == 0
        assert not project.wt.exists()


class TestFailClosed:
    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root 不受權限限制")
    def test_unreadable_include_is_unavailable(self, make_project):
        project = make_project()
        project.create()
        include = project.root / ".worktreeinclude"
        include.chmod(0)
        try:
            with pytest.raises(ignored_loss.IgnoredFilesUnavailable):
                project.findings()
        finally:
            include.chmod(0o644)

    def test_missing_include_without_framework_files_has_no_blocker(self, make_project):
        project = make_project()
        (project.root / ".worktreeinclude").unlink()
        project.create()
        assert project.findings().blockers == []

    def test_version_query_failure_is_unavailable(self, tmp_path):
        _write(tmp_path, ".claude/VERSION")
        with pytest.raises(framework_copy.FrameworkCompareUnavailable):
            framework_copy.framework_untracked(str(tmp_path))

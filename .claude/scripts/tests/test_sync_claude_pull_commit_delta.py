"""sync-claude-pull.py --commit-delta：consumer main 提交含 core .py 的 delta（issue #168）。

問題：3.9.0 主 checkout 守衛拒絕 main 上的 core .py 一般提交，sync-pull 收尾
整批提交無路可走。修法：子命令在暫時 worktree 提交 delta，再以 merge --no-ff
帶入 main（MERGE_HEAD 存在時守衛既有豁免）。

測試以 tmp_path 建立暫時 repo，並把真實 git-ref-transaction-content-guard
掛成該 repo 的 reference-transaction hook，不動本 repo 的 git 狀態。
"""
from __future__ import annotations

import importlib.util
import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "sync-claude-pull.py"
_spec = importlib.util.spec_from_file_location("sync_claude_pull_commit_delta", _SCRIPT)
assert _spec and _spec.loader
pull = importlib.util.module_from_spec(_spec)
sys.modules["sync_claude_pull_commit_delta"] = pull
_spec.loader.exec_module(pull)  # type: ignore[union-attr]

_GUARD = Path(__file__).resolve().parents[2] / "hooks" / "git-ref-transaction-content-guard.py"
_CORE_PY = ".claude/hooks/sample_hook.py"
_LIB_PY = ".claude/lib/sample_lib.py"


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        capture_output=True, text=True, check=check,
    )


def _write(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "consumer"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    # 守衛寫的 hook-logs 在 consumer 端屬忽略路徑；不排除會被當成未追蹤的 delta
    _write(root, ".git/info/exclude", ".claude/hook-logs/\n")
    _write(root, _CORE_PY, "VALUE = 1\n")
    _write(root, ".claude/sync-base.json", '{"last_synced_base_sha": "aaa"}\n')
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    # 把真實守衛掛成本 repo 的 reference-transaction hook
    hook = root / ".git" / "hooks" / "reference-transaction"
    hook.write_text(f'#!/bin/sh\nexec uv run --quiet --script "{_GUARD}" "$@"\n')
    hook.chmod(0o755)
    return root


def _make_delta(root: Path) -> None:
    _write(root, _CORE_PY, "VALUE = 2\n")
    _write(root, _LIB_PY, "NEW = True\n")
    _write(root, ".claude/sync-base.json", '{"last_synced_base_sha": "bbb"}\n')
    pull.write_pulled_untracked(root, {_LIB_PY})


def test_plain_core_py_commit_on_main_still_blocked(repo: Path) -> None:
    """正向對照：一般 core .py 提交在 main 仍被守衛擋下。"""
    _make_delta(repo)
    _git(repo, "add", "-A")
    result = _git(repo, "commit", "-q", "-m", "plain", check=False)
    assert result.returncode != 0, "守衛未生效，對照組失去鑑別力"


def test_commit_delta_lands_core_py_on_main(repo: Path) -> None:
    _make_delta(repo)
    before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    rc = pull.commit_delta(repo, "abc1234")
    assert rc == 0
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert head != before
    parents = _git(repo, "rev-list", "--parents", "-n", "1", "HEAD").stdout.split()
    assert len(parents) == 3, "應為 merge commit（兩個 parent）"
    assert "chore(sync)" in _git(repo, "log", "-1", "--format=%s").stdout
    assert (repo / _LIB_PY).read_text() == "NEW = True\n"
    # 守衛自己寫的 hook-logs 不屬 delta，排除後工作樹應乾淨
    dirty = [l for l in _git(repo, "status", "--porcelain").stdout.splitlines() if "hook-logs" not in l]
    assert dirty == []
    assert _git(repo, "stash", "list").stdout.strip() == ""
    assert _git(repo, "branch", "--list", "chore/sync-*").stdout.strip() == ""
    assert len(_git(repo, "worktree", "list").stdout.strip().splitlines()) == 1


def test_commit_delta_no_changes_is_noop(repo: Path) -> None:
    before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert pull.commit_delta(repo, "abc1234") == 0
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == before


def test_commit_delta_lands_skill_only_py_on_main(repo: Path) -> None:
    skill_py = ".claude/skills/x/y.py"
    _write(repo, skill_py, "VALUE = 1\n")
    _git(repo, "add", "--", skill_py)
    plain = _git(repo, "commit", "-q", "-m", "plain", check=False)
    assert plain.returncode != 0, "守衛未擋下 skill .py 的一般提交"
    assert pull.commit_delta(repo, "abc1234") == 0
    assert _head_changes(repo) == {f"A\t{skill_py}"}
    _assert_clean_landing(repo)


def test_commit_delta_ignores_non_claude_changes(repo: Path) -> None:
    _make_delta(repo)
    _write(repo, "other.txt", "unrelated\n")
    assert pull.commit_delta(repo, "abc1234") == 0
    assert (repo / "other.txt").exists()
    assert "other.txt" in _git(repo, "status", "--porcelain").stdout


def test_parse_args_commit_delta() -> None:
    assert pull.parse_args(["--commit-delta"]).commit_delta is True
    assert pull.parse_args([]).commit_delta is False


_OLD_PY = ".claude/lib/old_lib.py"


def _commit_old_lib(root: Path) -> None:
    """預先提交一個供刪除情境使用的檔案（以 .claude/ 下的非 core 路徑繞過守衛）。"""
    _write(root, ".claude/notes.md", "old\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "notes")


def _head(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def _head_changes(root: Path) -> set[str]:
    out = _git(root, "diff", "--name-status", "--no-renames", "HEAD^1", "HEAD").stdout
    return {line for line in out.splitlines() if "hook-logs" not in line}


_EXPECTED_CHANGES = {
    f"M\t{_CORE_PY}",
    f"A\t{_LIB_PY}",
    "M\t.claude/sync-base.json",
    "D\t.claude/notes.md",
}


def _assert_clean_landing(root: Path) -> None:
    dirty = [l for l in _git(root, "status", "--porcelain").stdout.splitlines() if "hook-logs" not in l]
    assert dirty == []
    assert _git(root, "stash", "list").stdout.strip() == ""
    assert _git(root, "branch", "--list", "chore/sync-*").stdout.strip() == ""


def test_commit_delta_with_all_delta_staged(repo: Path) -> None:
    _commit_old_lib(repo)
    _make_delta(repo)
    (repo / ".claude/notes.md").unlink()
    _git(repo, "add", "-A", "--", _CORE_PY, _LIB_PY, ".claude/sync-base.json", ".claude/notes.md")
    before = _head(repo)
    assert pull.commit_delta(repo, "abc1234") == 0
    assert _head(repo) != before
    assert _head_changes(repo) == _EXPECTED_CHANGES
    _assert_clean_landing(repo)


def test_commit_delta_with_partially_staged_delta(repo: Path) -> None:
    _commit_old_lib(repo)
    _make_delta(repo)
    (repo / ".claude/notes.md").unlink()
    _git(repo, "add", "--", _CORE_PY, ".claude/notes.md")
    assert pull.commit_delta(repo, "abc1234") == 0
    assert _head_changes(repo) == _EXPECTED_CHANGES
    _assert_clean_landing(repo)


def _commit_include(root: Path, migrated: bool) -> None:
    if migrated:
        _write(root, ".claude/.gitignore", "# claude-framework 1.0.0\n")
    _write(root, ".worktreeinclude", "old\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "include")


def test_not_migrated_leaves_unstaged_worktreeinclude_alone(repo: Path) -> None:
    _commit_include(repo, migrated=False)
    _make_delta(repo)
    _write(repo, ".worktreeinclude", "mine\n")
    assert pull.commit_delta(repo, "abc1234") == 0
    assert "M\t.worktreeinclude" not in _head_changes(repo)
    assert _git(repo, "status", "--porcelain", "--", ".worktreeinclude").stdout == " M .worktreeinclude\n"


def test_not_migrated_stops_on_staged_worktreeinclude(repo: Path) -> None:
    _commit_include(repo, migrated=False)
    _make_delta(repo)
    _write(repo, ".worktreeinclude", "mine\n")
    _git(repo, "add", ".worktreeinclude")
    before = _head(repo)
    assert pull.commit_delta(repo, "abc1234") == 1
    assert _head(repo) == before


def test_migrated_commits_worktreeinclude_and_says_so(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit_include(repo, migrated=True)
    _make_delta(repo)
    _write(repo, ".worktreeinclude", "new\n")
    assert pull.commit_delta(repo, "abc1234") == 0
    assert "M\t.worktreeinclude" in _head_changes(repo)
    assert "一併提交 .worktreeinclude" in capsys.readouterr().out
    _assert_clean_landing(repo)


def test_migrated_with_unchanged_worktreeinclude(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit_include(repo, migrated=True)
    _make_delta(repo)
    assert pull.commit_delta(repo, "abc1234") == 0
    assert ".worktreeinclude" not in capsys.readouterr().out
    _assert_clean_landing(repo)


@pytest.mark.parametrize("staged", [True, False])
def test_migrated_stops_on_deleted_worktreeinclude(repo: Path, staged: bool) -> None:
    _commit_include(repo, migrated=True)
    _make_delta(repo)
    (repo / ".worktreeinclude").unlink()
    if staged:
        _git(repo, "add", "-u", "--", ".worktreeinclude")
    before = (_head(repo), _git(repo, "status", "--porcelain").stdout)
    assert pull.commit_delta(repo, "abc1234") == 1
    assert (_head(repo), _git(repo, "status", "--porcelain").stdout) == before
    assert _git(repo, "stash", "list").stdout == ""


def test_non_utf8_ignore_file_is_treated_as_not_migrated(repo: Path) -> None:
    (repo / ".claude/.gitignore").write_bytes("# 註解\nx.txt\n".encode("big5"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "big5")
    _write(repo, ".worktreeinclude", "mine\n")
    _make_delta(repo)
    assert pull.commit_delta(repo, "abc1234") == 0
    assert "A\t.worktreeinclude" not in _head_changes(repo)
    assert (repo / ".worktreeinclude").read_text(encoding="utf-8") == "mine\n"


@pytest.mark.parametrize("stage_delta", [True, False])
def test_commit_delta_stops_on_staged_non_claude_change(
    repo: Path, stage_delta: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    _make_delta(repo)
    if stage_delta:
        _git(repo, "add", "--", ".claude")
    _write(repo, "other.txt", "unrelated\n")
    _git(repo, "add", "other.txt")
    before_head = _head(repo)
    before_index = _git(repo, "write-tree").stdout.strip()
    assert pull.commit_delta(repo, "abc1234") == 1
    assert "other.txt" in capsys.readouterr().out
    assert _head(repo) == before_head
    assert _git(repo, "write-tree").stdout.strip() == before_index
    assert _git(repo, "stash", "list").stdout.strip() == ""
    assert _git(repo, "branch", "--list", "chore/sync-*").stdout.strip() == ""
    assert len(_git(repo, "worktree", "list").stdout.strip().splitlines()) == 1


# ---- 不屬於本次拉取的未追蹤檔 ----


def _state(root: Path) -> tuple:
    """停手時必須不變的一切。"""
    return (
        _head(root), _git(root, "write-tree").stdout,
        _git(root, "status", "--porcelain", "-uall").stdout, _git(root, "stash", "list").stdout,
        _git(root, "branch", "--list", "chore/*").stdout, _git(root, "worktree", "list").stdout,
    )


KEPT = [
    ".claude/migration-backups/t.md", ".claude/logs/x.log", ".claude/.sync-state.json",
    ".claude/project-integration/.env", ".claude/skills/x/project-integration/__pycache__/a.pyc",
]


def test_unsynced_files_stay_on_disk_and_out_of_the_commit(repo: Path, capsys) -> None:
    _make_delta(repo)
    for rel in KEPT:
        _write(repo, rel, "{}\n")

    assert pull.commit_delta(repo, "abc1234") == 0

    out = capsys.readouterr().out
    changes = _head_changes(repo)
    for rel in KEPT:
        assert (repo / rel).read_text(encoding="utf-8") == "{}\n"
        assert f"A\t{rel}" not in changes
        assert rel in out
    assert f"A\t{_LIB_PY}" in changes


STOPPERS = [
    ".claude/notes/mine.md", ".claude/sync-preserve.yaml", ".claude/.gitignore",
    ".claude/project-integration/plans/p.md", ".claude/skills/x/project-integration/b.md",
]


@pytest.mark.parametrize("rel", STOPPERS)
def test_other_untracked_file_stops_before_any_change(repo: Path, capsys, rel: str) -> None:
    _make_delta(repo)
    _write(repo, rel, "mine\n")
    before = _state(repo)

    assert pull.commit_delta(repo, "abc1234") == 1

    assert rel in capsys.readouterr().out
    assert _state(repo) == before
    _git(repo, "add", rel)
    assert pull.commit_delta(repo, "abc1234") == 0
    assert f"A\t{rel}" in _head_changes(repo)


def test_printed_command_adds_only_the_listed_files(repo: Path, capsys) -> None:
    """沒有拉取紀錄時，照訊息做不會把備份檔加進去。"""
    _make_delta(repo)
    pull.write_pulled_untracked(repo, set())
    _write(repo, KEPT[0], "mine\n")
    assert pull.commit_delta(repo, "abc1234") == 1
    out = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
    command = next(line.strip() for line in out.splitlines() if "--pathspec-from-file" in line)

    subprocess.run(shlex.split(command), cwd=repo, check=True)

    assert pull.commit_delta(repo, "abc1234") == 0
    changes = _head_changes(repo)
    assert f"A\t{_LIB_PY}" in changes
    assert f"A\t{KEPT[0]}" not in changes
    assert (repo / KEPT[0]).is_file()


@pytest.mark.parametrize("ignored", [True, False])
def test_staged_delete_still_on_disk_stops(repo: Path, capsys, ignored: bool) -> None:
    rel = KEPT[0]
    _write(repo, rel, "mine\n")
    _git(repo, "add", rel)
    _git(repo, "commit", "-q", "-m", "backup")
    if ignored:
        _write(repo, ".git/info/exclude", f".claude/hook-logs/\n{rel}\n")
    _make_delta(repo)
    _git(repo, "rm", "-q", "--cached", rel)
    before = _state(repo)

    assert pull.commit_delta(repo, "abc1234") == 1

    assert "已暫存刪除" in capsys.readouterr().out
    assert _state(repo) == before


def test_staged_case_rename_is_not_a_delete_still_on_disk(repo: Path) -> None:
    _write(repo, ".claude/rules/Name.md", "n\n")
    _git(repo, "add", ".claude/rules/Name.md")
    _git(repo, "commit", "-q", "-m", "n")
    _git(repo, "mv", ".claude/rules/Name.md", ".claude/rules/name.md")

    assert pull._staged_deletes_on_disk(repo) == []


def test_staged_delete_of_python_file_says_how(repo: Path, capsys) -> None:
    _git(repo, "rm", "-q", "--cached", _CORE_PY)

    assert pull.commit_delta(repo, "abc1234") == 1

    assert "其中有 .py" in capsys.readouterr().out


def test_nested_repo_claude_dir_stops(tmp_path: Path, capsys) -> None:
    outer = tmp_path / "outer"
    _write(outer, ".claude/VERSION", "1\n")
    _write(outer, "a.txt", "a\n")
    for repo_dir in (outer / ".claude", outer):
        _git(repo_dir, "init", "-q")
    _git(outer / ".claude", "add", "-A")
    _git(outer / ".claude", "commit", "-q", "-m", "c")
    _git(outer, "add", "a.txt")
    _git(outer, "commit", "-q", "-m", "c")
    before = _state(outer)

    assert pull.commit_delta(outer, "abc1234") == 1

    assert ".claude/.git" in capsys.readouterr().out
    assert _state(outer) == before


def test_special_names_are_listed_but_not_in_the_command(repo: Path, capsys) -> None:
    _write(repo, ".claude/notes/[a].md", "x\n")
    _write(repo, ".claude/notes/plain.md", "x\n")
    _write(repo, ".claude/skills/mine/SKILL.md", "x\n")
    _git(repo / ".claude/skills/mine", "init", "-q")
    _git(repo / ".claude/skills/mine", "add", "-A")
    _git(repo / ".claude/skills/mine", "commit", "-q", "-m", "c")

    assert pull.commit_delta(repo, "abc1234") == 1

    out = capsys.readouterr().out
    assert "[a].md" in out and ".claude/skills/mine/" in out
    listed = pull.git_private_path(repo, "claude-sync-untracked-files").read_text("utf-8")
    assert listed == ".claude/notes/plain.md\n"
    command = next(line for line in out.splitlines() if "--pathspec-from-file" in line)
    assert command.endswith('"'), "顏色重設碼不可接在命令行尾"


def test_unwritable_list_file_still_lists_files(repo: Path, capsys) -> None:
    _write(repo, ".claude/notes/mine.md", "x\n")
    (repo / ".git/claude-sync-untracked-files").mkdir()

    assert pull.commit_delta(repo, "abc1234") == 1

    out = capsys.readouterr().out
    assert ".claude/notes/mine.md" in out and "清單檔寫不進去" in out
    assert "--pathspec-from-file" not in out


def test_git_failure_stops(tmp_path: Path, capsys) -> None:
    (tmp_path / ".claude").mkdir()
    assert pull.commit_delta(tmp_path, "abc1234") == 1
    assert "git ls-files 失敗" in capsys.readouterr().out


# ---- 拉取端的紀錄：真實拉取 ----


class _Lab:
    """假上游與已安裝第一版的專案，經 pull.main() 執行；只替換 clone 與結尾檢查。"""

    def __init__(self, tmp_path: Path, monkeypatch, base: bool = True) -> None:
        self.monkeypatch = monkeypatch
        self.upstream, self.project = tmp_path / "up", tmp_path / "proj"
        self.upstream.mkdir()
        _git(self.upstream, "init", "-q")
        first = self.release({"VERSION": "1.0.0\n", "rules/a.md": "a1\n"})
        shutil.copytree(
            self.upstream, self.project / ".claude", ignore=shutil.ignore_patterns(".git")
        )
        if base:
            _write(
                self.project, ".claude/sync-base.json", json.dumps({"last_synced_base_sha": first})
            )
        _git(self.project, "init", "-q", "-b", "main")
        for key in ("user.name", "user.email"):
            _git(self.project, "config", key, "t@t")
        (tmp_path / "tmp").mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
        monkeypatch.setattr(pull, "find_project_root", lambda: self.project)
        monkeypatch.setattr(
            pull, "clone_repo", lambda dest: shutil.copytree(self.upstream, dest, dirs_exist_ok=True)
        )
        monkeypatch.setattr(pull, "_decide_script_upgrade", lambda *_a, **_k: (False, None))
        monkeypatch.setattr(pull, "report_skill_repo_drift", lambda *_a, **_k: "")
        monkeypatch.setattr(pull, "verify_hook_imports", lambda *_a, **_k: 0)

    def release(self, files: dict[str, str]) -> str:
        for rel, text in files.items():
            _write(self.upstream, rel, text)
        _git(self.upstream, "add", "-A")
        _git(self.upstream, "commit", "-q", "-m", "r")
        return _head(self.upstream)

    def commit(self) -> None:
        _git(self.project, "add", "-A")
        _git(self.project, "commit", "-q", "-m", "c")

    def run(self, *argv: str) -> int:
        self.monkeypatch.setattr(sys, "argv", ["sync-claude-pull.py", *argv])
        try:
            pull.main()
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 1
        return 0


@pytest.mark.parametrize("state_file", ["tracked", "not-ignored"])
def test_commit_leaves_next_pull_unblocked(tmp_path, monkeypatch, state_file: str) -> None:
    """狀態檔受追蹤或沒有忽略時，提交後的清理不可弄髒工作區。"""
    lab = _Lab(tmp_path, monkeypatch)
    if state_file == "tracked":
        _write(lab.project, ".claude/.sync-state.json", "{}\n")
    lab.commit()
    for number in (1, 2):
        lab.release({f"rules/new{number}.md": "n\n", "rules/a.md": f"a{number + 1}\n"})
        assert lab.run() == 0
        assert lab.run("--commit-delta") == 0
        assert f"A\t.claude/rules/new{number}.md" in _head_changes(lab.project)
        assert _git(lab.project, "diff", "--name-only", "HEAD").stdout == ""


def test_first_pull_commits_new_sync_base(tmp_path, monkeypatch) -> None:
    lab = _Lab(tmp_path, monkeypatch, base=False)
    lab.commit()
    lab.release({"rules/new.md": "n\n"})
    assert lab.run("--confirm-overlay") == 0
    assert lab.run("--commit-delta") == 0
    assert {"A\t.claude/sync-base.json", "A\t.claude/rules/new.md"} <= _head_changes(lab.project)


def test_conflict_round_records_new_files(tmp_path, monkeypatch) -> None:
    lab = _Lab(tmp_path, monkeypatch)
    _write(lab.project, ".claude/rules/a.md", "mine\n")
    lab.commit()
    lab.release({"rules/a.md": "a2\n", "rules/new.md": "n\n"})
    assert lab.run() == 1
    _write(lab.project, ".claude/rules/a.md", "merged\n")
    assert lab.run("--resolve-done") == 0
    assert lab.run("--commit-delta") == 0
    assert "A\t.claude/rules/new.md" in _head_changes(lab.project)


@pytest.mark.parametrize("renamed", [False, True])
def test_file_committed_by_hand_is_no_longer_part_of_the_pull(
    tmp_path, monkeypatch, capsys, renamed: bool
) -> None:
    """拉取、手動提交、停止追蹤（或改名）、同路徑改放自己的內容、再拉取。"""
    lab = _Lab(tmp_path, monkeypatch)
    lab.commit()
    lab.release({"rules/new.md": "n\n"})
    assert lab.run() == 0
    if renamed:  # 提交裡只看得到新名時，舊名會被當成沒提交過
        lab.commit()
        _git(lab.project, "mv", ".claude/rules/new.md", ".claude/rules/other.md")
        pull.write_pulled_untracked(lab.project, {".claude/rules/new.md"})
        _git(lab.project, "commit", "-q", "-m", "mv")
    else:
        lab.commit()
        _git(lab.project, "rm", "-q", "--cached", ".claude/rules/new.md")
        _git(lab.project, "commit", "-q", "-m", "stop")
    _write(lab.project, ".claude/rules/new.md", "private\n")
    lab.release({"rules/a.md": "a2\n", "rules/new2.md": "n\n"})
    assert lab.run() == 0
    before = _state(lab.project)
    capsys.readouterr()

    assert lab.run("--commit-delta") == 1

    out = capsys.readouterr().out
    assert ".claude/rules/new.md" in out and ".claude/rules/new2.md" not in out
    assert _state(lab.project) == before


@pytest.mark.parametrize("head", ["", "0" * 40])
def test_record_with_unknown_head_counts_as_no_record(repo: Path, head: str) -> None:
    pull.write_pulled_untracked(repo, {_LIB_PY})
    assert pull.read_pulled_untracked(repo) == {_LIB_PY}
    record = pull.git_private_path(repo, "claude-sync-pulled-files")
    record.write_text(f"{head}\n{_LIB_PY}\n", encoding="utf-8")
    assert pull.read_pulled_untracked(repo) == set()


def test_record_is_per_worktree_and_untouched_when_pull_stops(tmp_path, monkeypatch) -> None:
    lab = _Lab(tmp_path, monkeypatch)
    lab.commit()
    linked = tmp_path / "linked"
    _git(lab.project, "worktree", "add", "-q", "-b", "side", str(linked))
    pull.write_pulled_untracked(linked, {".claude/x.md"})
    assert pull.read_pulled_untracked(lab.project) == set()
    assert pull.read_pulled_untracked(linked) == {".claude/x.md"}

    (lab.project / ".claude/rules/a.md").unlink()
    (lab.project / ".claude/rules/a.md").symlink_to(tmp_path / "tmp")
    lab.commit()
    lab.release({"rules/a.md": "a2\n", "rules/new.md": "n\n"})
    assert lab.run() == 1
    assert pull.read_pulled_untracked(lab.project) == set()
    assert not (lab.project / ".claude/.sync-state.json").exists()

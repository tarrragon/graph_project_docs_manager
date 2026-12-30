"""SessionStart 對框架不進版控的專案：版本不同、已忽略仍追蹤兩項提示.

以真實 hook 腳本餵 stdin，專案是 tmp_path 的拋棄式 repo；忽略清單由 ignore_lines 產生。
"""

import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CLAUDE_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CLAUDE_DIR))

from lib.framework_gitignore import ignore_lines  # noqa: E402
from lib.framework_untrack import untrack_only  # noqa: E402

HOOK_PATH = CLAUDE_DIR / "hooks" / "session-start-gitignore-check-hook.py"
ENTRIES = ["VERSION", "hooks/", "rules/"]
VERSION_NOTE = "這台機器的框架是"
TRACKED_NOTE = "個已忽略的框架檔仍被 git 追蹤"
VERSION_FAILED = "無法比對框架版本"
TRACKED_FAILED = "無法檢查框架檔是否仍被追蹤"
ALL_NOTES = (VERSION_NOTE, TRACKED_NOTE, VERSION_FAILED, TRACKED_FAILED)
INSTALL = "uv run .claude/scripts/sync-claude-pull.py --install"


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def write(repo, name, text="x\n"):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def commit(repo, *paths):
    git(repo, "add", "-f", *paths)
    git(repo, "-c", "user.email=a@b", "-c", "user.name=a",
        "-c", "core.hooksPath=/dev/null", "commit", "-qm", "c")


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "feat/test")
    return r


def make_framework(repo, header="3.12.0", disk="3.12.0", tracked=False):
    """框架檔在磁碟；header 非 None 時寫入工具產生的忽略清單。tracked 時框架檔在索引。"""
    for name in (".claude/hooks/a.py", ".claude/rules/r.md", ".claude/own.md"):
        write(repo, name)
    if disk is not None:
        write(repo, ".claude/VERSION", f"{disk}\n")
    write(repo, ".claude/.gitignore", "".join(
        f"{line}\n" for line in ignore_lines(header or "0", ENTRIES, set()))
        if header is not None else "/hooks/\n")
    paths = [".claude/own.md", ".claude/.gitignore"]
    if tracked:
        paths += [".claude/hooks/a.py", ".claude/rules/r.md"]
    commit(repo, *paths)


def run_hook(repo, extra_env=None):
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(repo), **(extra_env or {})}
    proc = subprocess.run(
        [sys.executable, str(HOOK_PATH)],
        input=json.dumps({"hook_event_name": "SessionStart"}),
        capture_output=True, text=True, cwd=repo, env=env, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    output = json.loads(proc.stdout)
    return (output.get("systemMessage", ""),
            output.get("hookSpecificOutput", {}).get("additionalContext", ""))


def notes(message):
    return [line for line in message.splitlines() if any(k in line for k in ALL_NOTES)]


def snapshot(repo):
    """專案內每個檔的雜湊；hook 日誌目錄是 hook 框架自己的輸出，不算專案檔。"""
    return {
        str(p.relative_to(repo)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in repo.rglob("*")
        if p.is_file() and "hook-logs" not in p.parts
    }


def test_version_difference_is_reported_with_install_command(repo):
    make_framework(repo, header="3.13.0", disk="3.12.0")

    for text in run_hook(repo):
        assert "這台機器的框架是 3.12.0，專案使用 3.13.0" in text
        assert INSTALL in text
        assert TRACKED_NOTE not in text


def test_tracked_ignored_files_are_reported_and_remedy_passes_the_guard(repo):
    make_framework(repo, tracked=True)
    write(repo, ".claude/own.md", "modified\n")
    write(repo, ".claude/new.md")

    message, context = run_hook(repo)

    for text in (message, context):
        assert f"2 {TRACKED_NOTE}" in text
        assert ".claude/hooks/a.py、.claude/rules/r.md" in text
        assert "git rm --cached" in text
    # 照提示的命令實跑：工作區另有未提交的自建檔，遷移守衛仍須放行
    command = message.split("在主 checkout 的 main 執行 ", 1)[1].split("，再 git add", 1)[0]
    subprocess.run(command, shell=True, cwd=repo, check=True)
    git(repo, "add", ".claude/.gitignore")
    git(repo, "-c", "user.email=a@b", "-c", "user.name=a",
        "-c", "core.hooksPath=/dev/null", "commit", "-qm", "untrack")
    head, parent = git(repo, "rev-parse", "HEAD", "HEAD~1").split()
    allowed, reasons = untrack_only(repo, parent, head)
    assert reasons == []
    assert allowed == {".claude/hooks/a.py", ".claude/rules/r.md"}
    assert notes(run_hook(repo)[0]) == []


def test_only_three_examples_are_listed(repo):
    make_framework(repo, tracked=True)
    for index in range(4):
        write(repo, f".claude/hooks/h{index}.py")
    commit(repo, ".claude/hooks")

    message, _ = run_hook(repo)

    assert f"6 {TRACKED_NOTE}" in message
    assert "（例：.claude/hooks/a.py、.claude/hooks/h0.py、.claude/hooks/h1.py）" in message


def test_project_file_ignored_by_root_rules_is_not_counted_nor_untracked(repo):
    make_framework(repo, tracked=True)
    write(repo, ".gitignore", "/.claude/own.md\n")

    message, _ = run_hook(repo)

    assert f"2 {TRACKED_NOTE}" in message
    command = message.split("在主 checkout 的 main 執行 ", 1)[1].split("，再 git add", 1)[0]
    subprocess.run(command, shell=True, cwd=repo, check=True)
    assert git(repo, "ls-files", ".claude").split() == [".claude/.gitignore", ".claude/own.md"]


def test_both_problems_list_tracked_first(repo):
    make_framework(repo, header="3.13.0", tracked=True)

    message, _ = run_hook(repo)

    first, second = notes(message)
    assert TRACKED_NOTE in first
    assert VERSION_NOTE in second
    assert "先處理上一則" in second


def test_same_version_without_leftovers_is_silent(repo):
    make_framework(repo)

    for text in run_hook(repo):
        assert notes(text) == []


def test_versioned_framework_without_header_is_not_checked(repo):
    make_framework(repo, header=None, disk="9.9.9", tracked=True)
    assert git(repo, "ls-files", "-ci", "--exclude-standard").split() == [".claude/hooks/a.py"]

    for text in run_hook(repo):
        assert notes(text) == []


def test_project_without_ignore_list_is_not_checked(repo):
    write(repo, ".claude/VERSION", "3.12.0\n")

    assert notes(run_hook(repo)[0]) == []


def test_missing_version_file_shows_reason(repo):
    make_framework(repo, disk=None)

    for text in run_hook(repo):
        assert VERSION_FAILED in text
        assert "VERSION" in text.split(VERSION_FAILED, 1)[1]


def test_header_without_version_shows_reason(repo):
    make_framework(repo)
    write(repo, ".claude/.gitignore", "# claude-framework 3.12.0\n/hooks/\n")

    assert VERSION_FAILED in run_hook(repo)[0]


def test_unreadable_ignore_list_shows_reason(repo):
    (repo / ".claude" / ".gitignore").mkdir(parents=True)

    for text in run_hook(repo):
        assert VERSION_FAILED in text
        assert ".claude/.gitignore" in text


def test_git_ls_files_failure_shows_reason(repo):
    make_framework(repo, header="3.13.0")
    (repo / ".git" / "index").write_bytes(b"broken")

    for text in run_hook(repo):
        assert TRACKED_FAILED in text
        assert "git ls-files" in text
        assert VERSION_NOTE in text


def test_inherited_git_index_file_is_ignored(repo, tmp_path):
    make_framework(repo, tracked=True)

    message, _ = run_hook(repo, {"GIT_INDEX_FILE": str(tmp_path / "other-index")})

    assert f"2 {TRACKED_NOTE}" in message


def test_project_files_are_unchanged(repo):
    make_framework(repo, header="3.13.0", tracked=True)
    before = snapshot(repo)

    message, _ = run_hook(repo)

    assert len(notes(message)) == 2
    assert snapshot(repo) == before


def load_hook():
    spec = importlib.util.spec_from_file_location("gitignore_hook_under_test", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_only_local_git_subprocesses_are_started(repo, monkeypatch, capsys):
    make_framework(repo, header="3.13.0", tracked=True)
    hook = load_hook()
    started = []
    real_popen = subprocess.Popen

    class Spy(real_popen):
        def __init__(self, args, *rest, **kwargs):
            started.append(list(args))
            super().__init__(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", Spy)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"hook_event_name": "SessionStart"}'))
    monkeypatch.chdir(repo)

    assert hook.main() == 0
    assert TRACKED_NOTE in capsys.readouterr().out
    assert started
    assert not [a for a in started if "sync-claude-pull" in " ".join(a)
                or a[0] != "git"
                or {"fetch", "pull", "clone", "ls-remote", "push"} & set(a)]

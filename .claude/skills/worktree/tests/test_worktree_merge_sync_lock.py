"""
merge 寫入 main 後同步共用 index 遇 index.lock 的重試與失敗警告（3.9.0-W1-021）

以人為建立的 .git/index.lock 模擬：退避期間移除鎖 = 重試成功；鎖不移除 = 最終失敗，
須輸出「勿裸 commit」與復原步驟並寫入 worktree-merge.log。
"""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import merge_cas as mc  # noqa: E402


def git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def commit_file(repo, name, text, msg):
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-m", msg)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-b", "main")
    git(r, "config", "user.email", "t@example.com")
    git(r, "config", "user.name", "t")
    commit_file(r, "a.txt", "a\n", "base a")
    commit_file(r, "b.txt", "b\n", "base b")
    git(r, "checkout", "-b", "feat")
    commit_file(r, "b.txt", "b-feat\n", "feat b")
    git(r, "checkout", "main")
    return r


def test_lock_released_during_backoff_retry_succeeds(repo, monkeypatch):
    lock = repo / ".git" / "index.lock"
    lock.write_text("")
    sleeps = []

    def release(seconds):
        sleeps.append(seconds)
        lock.unlink(missing_ok=True)

    monkeypatch.setattr(mc, "_sleep", release)

    out = mc.merge_branch_cas("feat", repo=str(repo))

    assert out.ok and sleeps, "同步應至少退避一次"
    assert out.synced == ["b.txt"] and out.skipped == []
    assert git(repo, "status", "--porcelain") == ""


def test_persistent_lock_warns_no_bare_commit_and_logs(repo, monkeypatch, capsys):
    (repo / ".git" / "index.lock").write_text("")
    monkeypatch.setattr(mc, "_sleep", lambda _s: None)

    out = mc.merge_branch_cas("feat", repo=str(repo))

    assert out.ok and out.synced == [] and "b.txt" in out.skipped
    err = capsys.readouterr().err
    assert "勿裸 commit" in err and "git restore" in err
    log = (repo / ".claude" / "logs" / "worktree-merge.log").read_text()
    assert "勿裸 commit" in log


def test_file_staged_by_others_during_backoff_is_kept(repo, monkeypatch):
    """退避期間他人暫存同檔：重試前重新比對，不覆寫。"""
    lock = repo / ".git" / "index.lock"
    lock.write_text("")

    def stage(_seconds):
        if lock.exists():
            lock.unlink()
            (repo / "b.txt").write_text("other\n")
            git(repo, "add", "b.txt")

    monkeypatch.setattr(mc, "_sleep", stage)

    out = mc.merge_branch_cas("feat", repo=str(repo))

    assert out.ok and out.synced == [] and out.skipped == ["b.txt"]
    assert (repo / "b.txt").read_text() == "other\n" and git(repo, "show", ":b.txt") == "other"


def test_half_done_attempt_is_finished_on_retry(repo, monkeypatch):
    """上一次嘗試已更新 index、工作區未寫：重試時接受這種狀態並補完。"""
    real, failed = mc._git_raw, []

    def flaky(args, cwd, input_bytes=None):
        if args[0] == "checkout-index" and not failed:
            failed.append(args)
            return subprocess.CompletedProcess(args, 128, b"", b"fatal: Unable to create index.lock")
        return real(args, cwd, input_bytes)

    monkeypatch.setattr(mc, "_git_raw", flaky)
    monkeypatch.setattr(mc, "_sleep", lambda _s: None)

    out = mc.merge_branch_cas("feat", repo=str(repo))

    assert failed and out.synced == ["b.txt"] and out.skipped == []
    assert git(repo, "status", "--porcelain") == ""


def fail_once(monkeypatch, command, exc):
    """指定的 git 子命令第一次呼叫時拋 exc，其餘照常。"""
    real, done = mc._git_raw, []

    def patched(args, cwd, input_bytes=None):
        if args[0] == command and not done:
            done.append(args)
            raise exc
        return real(args, cwd, input_bytes)

    monkeypatch.setattr(mc, "_git_raw", patched)


def add_branch(repo, name, files):
    git(repo, "checkout", "-b", name, "main")
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", name)
    git(repo, "checkout", "main")


def test_failure_guide_names_only_files_of_this_merge(repo, monkeypatch, capsys):
    """寫工作區時逾時：指引只列本次的檔，他人已暫存的 a.txt 不在還原命令內。"""
    (repo / "a.txt").write_text("other\n")
    git(repo, "add", "a.txt")
    fail_once(monkeypatch, "checkout-index", subprocess.TimeoutExpired("git", 60))

    out = mc.merge_branch_cas("feat", repo=str(repo))

    err = capsys.readouterr().err
    assert out.ok and "b.txt" in out.skipped
    assert "--source=HEAD -- b.txt\n" in err and "a.txt" not in err
    git(repo, "restore", "--staged", "--worktree", "--source=HEAD", "--", "b.txt")
    assert git(repo, "status", "--porcelain", "-uno") == "M  a.txt"


def test_verify_failure_does_not_tell_to_restore(repo, monkeypatch, capsys):
    fail_once(monkeypatch, "ls-tree", subprocess.TimeoutExpired("git", 60))

    out = mc.merge_branch_cas("feat", repo=str(repo))

    err = capsys.readouterr().err
    assert out.ok and out.synced == ["b.txt"] and out.skipped == []
    assert "三平面核對沒有完成" in err and "git restore" not in err


def test_interrupted_single_merge_is_completed(repo, monkeypatch):
    fail_once(monkeypatch, "checkout-index", KeyboardInterrupt("收到 SIGTERM"))

    with pytest.raises(KeyboardInterrupt):
        mc.merge_branch_cas("feat", repo=str(repo))

    assert (repo / "b.txt").read_text() == "b-feat\n" and git(repo, "status", "--porcelain") == ""


# 子行程在寫工作區之前對自己送真實 SIGTERM；不帶 hold，轉換須由同步路徑自己提供。
_SIGTERM_DURING_SYNC = """
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import merge_cas as mc
real, fired = mc._git_raw, []

def raw(args, cwd, input_bytes=None):
    if args[0] == "checkout-index" and not fired:
        fired.append(1)
        os.kill(os.getpid(), signal.SIGTERM)
    return real(args, cwd, input_bytes)

mc._git_raw = raw
mc.merge_branch_cas("feat", repo=sys.argv[2])
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 無法對行程送 SIGTERM 並攔截")
def test_real_sigterm_during_single_merge_is_completed(repo):
    proc = subprocess.run([sys.executable, "-c", _SIGTERM_DURING_SYNC, str(Path(mc.__file__).parent), str(repo)],
                          capture_output=True, text=True, timeout=60)

    assert proc.returncode != 0, proc.stdout + proc.stderr
    git(repo, "merge-base", "--is-ancestor", "feat", "main")
    assert git(repo, "status", "--porcelain", "-uno") == "", proc.stderr


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_untracked_parent_is_not_removed(repo, tmp_path, kind):
    """分支新增 notes/x.md，主 checkout 有未追蹤的 notes：略過並列名，不刪 notes。"""
    add_branch(repo, "notes", {"notes/x.md": "x\n"})
    if kind == "file":
        (repo / "notes").write_text("筆記\n")
    else:
        (tmp_path / "elsewhere").mkdir()
        (repo / "notes").symlink_to(tmp_path / "elsewhere")

    out = mc.merge_branch_cas("notes", repo=str(repo))

    assert out.ok and out.skipped == ["notes/x.md"]
    assert (repo / "notes").read_text() == "筆記\n" if kind == "file" else (repo / "notes").is_symlink()


def test_tracked_file_replaced_by_directory_is_synced(repo):
    git(repo, "checkout", "-b", "swap")
    git(repo, "rm", "-q", "a.txt")
    (repo / "a.txt").mkdir()
    (repo / "a.txt" / "x.md").write_text("x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "swap")
    git(repo, "checkout", "main")

    out = mc.merge_branch_cas("swap", repo=str(repo))

    assert out.skipped == [] and git(repo, "status", "--porcelain") == ""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 沒有執行權限位")
def test_mode_change_by_others_is_kept(repo):
    (repo / "b.txt").chmod(0o755)

    out = mc.merge_branch_cas("feat", repo=str(repo))

    assert out.synced == [] and out.skipped == ["b.txt"]
    assert (repo / "b.txt").stat().st_mode & 0o100


def test_mismatch_after_sync_is_recorded(repo, monkeypatch):
    """同步後 index 被改回舊版：立即核對要列出。"""
    real, old = mc._git_raw, git(repo, "rev-parse", "main:b.txt")

    def patched(args, cwd, input_bytes=None):
        proc = real(args, cwd, input_bytes)
        if args[0] == "checkout-index":
            git(repo, "update-index", "--cacheinfo", f"100644,{old},b.txt")
        return proc

    monkeypatch.setattr(mc, "_git_raw", patched)

    assert mc.merge_branch_cas("feat", repo=str(repo)).mismatched == ["b.txt"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 檔名不可含這些字元")
def test_unusual_names_are_compared(repo):
    names = ["中文 檔.md", '"quoted".md', "line\nbreak.md", "cr\r.md", "-dash.md"]
    add_branch(repo, "names1", {name: "1\n" for name in names})
    assert sorted(mc.merge_branch_cas("names1", repo=str(repo)).synced) == sorted(names)
    add_branch(repo, "names2", {name: "2\n" for name in names})

    out = mc.merge_branch_cas("names2", repo=str(repo))

    assert sorted(out.synced) == sorted(names) and out.skipped == [] and git(repo, "status", "--porcelain") == ""


def test_files_are_hashed_in_one_call(repo, monkeypatch):
    add_branch(repo, "many1", {f"m{i}.txt": "1\n" for i in range(20)})
    mc.merge_branch_cas("many1", repo=str(repo))
    add_branch(repo, "many2", {f"m{i}.txt": "2\n" for i in range(20)})
    real, calls = mc._git_raw, []
    monkeypatch.setattr(mc, "_git_raw", lambda args, *rest: calls.append(args[0]) or real(args, *rest))

    out = mc.merge_branch_cas("many2", repo=str(repo))

    assert len(out.synced) == 20 and calls.count("hash-object") == 1 and calls.count("ls-tree") == 1

"""wait_sessions.py 測試：以子行程執行整支腳本，斷言只看結束碼與文字，不量耗時。

HOME 指向 tmp（session 檔位置），--project-dir 指向 tmp 內 git init 的 repo。
E2 對照：別的專案、前綴相同的路徑、行程已結束、檔案寫到一半、目錄不存在，都不得算成已啟動。
"""
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "wait_sessions.py"
# pid 1 必定存在；session 檔不寫 procStart 時存活判定只看 pid 存在
LIVE_PID = 1
# 預期逾時的案例用短逾時；預期成功的案例同值即可（第一次查詢就結束）
SHORT_WAIT = ("--timeout", "1", "--interval", "0.2")
# 等待中才啟動的案例：逾時要遠大於下方的觀察時間
LONG_WAIT = ("--timeout", "20", "--interval", "0.2")
# 觀察「只出現一部分時不結束」的秒數
STILL_RUNNING_CHECK_SECONDS = 1.5


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q")
    return path


def git(cwd: Path, *args: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    env = {"HOME": str(cwd), "PATH": "/usr/bin:/bin"}
    subprocess.run(["git", *identity, *args], cwd=cwd, env=env, check=True, capture_output=True, timeout=30)


def sessions_path(home: Path) -> Path:
    return home / ".claude" / "sessions"


def write_session(home: Path, stem: str, name: str, cwd: Path, pid: int = LIVE_PID) -> None:
    directory = sessions_path(home)
    directory.mkdir(parents=True, exist_ok=True)
    record = {"pid": pid, "name": name, "cwd": str(cwd)}
    (directory / f"{stem}.json").write_text(json.dumps(record), encoding="utf-8")


def command(project: Path, names: tuple[str, ...], wait: tuple[str, ...]) -> list[str]:
    return [sys.executable, str(SCRIPT), *names, "--project-dir", str(project), *wait]


def env_for(home: Path) -> dict:
    return {"HOME": str(home), "PATH": "/usr/bin:/bin", "HOOK_TEST_ISOLATION": "1"}


def run(home: Path, project: Path, *names: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        command(project, names, SHORT_WAIT), capture_output=True, text=True, env=env_for(home), timeout=30
    )


def assert_timeout(result: subprocess.CompletedProcess, absent: str) -> None:
    assert result.returncode == 1, result.stderr
    assert result.stderr.strip() == f"[wait_sessions] 逾時 1 秒，尚未啟動：{absent}"


def test_all_names_present_exits_ready(home, repo):
    write_session(home, "1", "線一", repo)
    write_session(home, "2", "線二", repo)
    result = run(home, repo, "線一", "線二")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[wait_sessions] 已全部啟動：線一、線二"


def test_partial_times_out_listing_only_missing(home, repo):
    write_session(home, "1", "線一", repo)
    assert_timeout(run(home, repo, "線一", "線二"), "線二")


def test_keeps_waiting_until_late_session_appears(home, repo):
    write_session(home, "1", "線一", repo)
    process = subprocess.Popen(
        command(repo, ("線一", "線二"), LONG_WAIT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env_for(home),
    )
    try:
        time.sleep(STILL_RUNNING_CHECK_SECONDS)
        assert process.poll() is None, "只出現一部分時不應結束"
        write_session(home, "2", "線二", repo)
        stdout, stderr = process.communicate(timeout=30)
    finally:
        process.kill()
    assert process.returncode == 0, stderr
    assert "已全部啟動：線一、線二" in stdout


@pytest.mark.parametrize("sibling", ["other-project", "repo-other"])
def test_same_name_outside_project_does_not_count(home, repo, sibling):
    outside = repo.parent / sibling
    outside.mkdir()
    write_session(home, "1", "線一", outside)
    assert_timeout(run(home, repo, "線一"), "線一")


def test_cwd_in_project_subdirectory_counts(home, repo):
    subdirectory = repo / "a" / "b"
    subdirectory.mkdir(parents=True)
    write_session(home, "1", "線一", subdirectory)
    result = run(home, repo, "線一")
    assert result.returncode == 0, result.stderr


def test_cwd_in_linked_worktree_counts(home, repo):
    linked = repo.parent / "linked"
    git(repo, "commit", "-q", "--allow-empty", "-m", "init")
    git(repo, "worktree", "add", "-q", str(linked))
    write_session(home, "1", "線一", linked)
    result = run(home, repo, "線一")
    assert result.returncode == 0, result.stderr


def test_ended_process_does_not_count(home, repo):
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait(timeout=30)
    write_session(home, "1", "線一", repo, pid=ended.pid)
    assert_timeout(run(home, repo, "線一"), "線一")


def test_half_written_file_does_not_count(home, repo):
    sessions_path(home).mkdir(parents=True)
    (sessions_path(home) / "1.json").write_text('{"pid": 1, "name": "線一", "cw', encoding="utf-8")
    assert_timeout(run(home, repo, "線一"), "線一")


def test_missing_sessions_directory_is_reported(home, repo):
    result = run(home, repo, "線一")
    assert result.returncode == 1, result.stderr
    assert f"尚未啟動：線一（session 目錄讀不到：{sessions_path(home)}）" in result.stderr


def test_non_git_project_dir_exits_two(home, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    write_session(home, "1", "線一", plain)
    result = run(home, plain, "線一")
    assert result.returncode == 2, result.stderr
    assert f"取不到本專案的 checkout 清單：{plain}" in result.stderr

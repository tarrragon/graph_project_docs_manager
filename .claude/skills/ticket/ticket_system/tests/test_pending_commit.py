"""接手標記（pending_commit）的寫入、合併、讀取失敗與位置。

正向對照：每個「不寫／不拋」的斷言同檔都有寫入成功的對照。
"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from ticket_system.lib import pending_commit

_TID = "0.0.0-W0-001"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """使用真實標記位置（git common dir），故清掉 conftest 的導向。"""
    monkeypatch.setattr(pending_commit, "_PENDING_DIR", None)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-a")
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / f"{_TID}.md").write_text("v1\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def _write(repo: Path, paths=None, append=None, message="m1") -> bool:
    return pending_commit.write(
        _TID, paths or [str(repo / f"{_TID}.md")], message, append_lines=append
    )


def test_write_creates_marker_in_common_dir(repo):
    assert _write(repo, append={str(repo / "log.md"): "- line\n"}) is True
    marker = repo / ".git" / "ticket-pending" / f"{_TID}-commit.json"
    data = json.loads(marker.read_text(encoding="utf-8"))
    assert data["ticket_id"] == _TID
    assert data["kind"] == "commit"
    assert Path(data["repo"]).resolve() == repo.resolve()
    assert data["paths"] == [str(repo / f"{_TID}.md")]
    assert data["append_lines"] == {str(repo / "log.md"): "- line\n"}
    assert data["message"] == "m1"
    assert data["session_id"] == "sess-a"
    assert data["created_at"]
    assert _git(repo, "status", "--porcelain") == ""


def test_same_ticket_merges_paths_and_lines(repo):
    log = str(repo / "log.md")
    _write(repo, append={log: "- line\n"})
    _write(repo, paths=[str(repo / f"{_TID}.md"), str(repo / "other.md")],
           append={log: "- line\n- second\n"}, message="m2")
    [(_, data)] = pending_commit.list_markers(cwd=str(repo))
    assert data["paths"] == [str(repo / f"{_TID}.md"), str(repo / "other.md")]
    assert data["append_lines"][log] == "- line\n- second\n"
    assert data["message"] == "m2"


def test_linked_worktree_shares_marker_dir(repo, tmp_path_factory):
    wt = tmp_path_factory.mktemp("wt") / "wt"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "side")
    assert _write(wt, paths=[str(wt / f"{_TID}.md")]) is True
    assert len(pending_commit.list_markers(cwd=str(repo))) == 1


def test_outside_repo_returns_false_with_stderr(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pending_commit, "_PENDING_DIR", None)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert pending_commit.write(_TID, [str(tmp_path / "a.md")], "m") is False
    assert "接手標記寫入失敗" in capsys.readouterr().err


def test_missing_directory_returns_false_with_stderr(repo, capsys):
    assert _write(repo, paths=[str(repo / "nope" / "a.md")]) is False
    assert "接手標記寫入失敗" in capsys.readouterr().err


def test_list_empty_when_dir_absent(repo):
    assert pending_commit.list_markers(cwd=str(repo)) == []


@pytest.mark.parametrize("content", ["", "{}", "not json", "[1]"])
def test_unreadable_marker_is_skipped_with_stderr(repo, capsys, content):
    _write(repo)
    bad = repo / ".git" / "ticket-pending" / "bad-commit.json"
    bad.write_text(content)
    markers = pending_commit.list_markers(cwd=str(repo))
    assert [d["ticket_id"] for _, d in markers] == [_TID]
    assert "bad-commit.json" in capsys.readouterr().err


def test_delete_removes_marker(repo):
    _write(repo)
    [(path, _)] = pending_commit.list_markers(cwd=str(repo))
    pending_commit.delete(path)
    assert pending_commit.list_markers(cwd=str(repo)) == []


def test_unrecorded_lines_drops_only_lines_already_in_head(repo):
    log = repo / "log.md"
    log.write_text("### d\n\n- old\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "log")
    strip = pending_commit.unrecorded_lines
    assert strip(str(repo), str(log), "- old\n") == ""
    assert strip(str(repo), str(log), "\n### d\n\n- old\n") == ""
    assert strip(str(repo), str(log), "- new\n") == "- new\n"
    assert strip(str(repo), str(log), "\n### d\n\n- new\n") == "- new\n"
    assert strip(str(repo), str(log), "\n### e\n\n- new\n") == "\n### e\n\n- new\n"


# ---------------------------------------------------------------------------
# 鎖、內容紀錄、損毀、分類、後續提交清理
# ---------------------------------------------------------------------------

_SKILL_DIR = Path(__file__).resolve().parents[2]
_WRITER = """
import sys
sys.path.insert(0, sys.argv[1])
from ticket_system.lib import pending_commit
repo, log, proc = sys.argv[2], sys.argv[3], sys.argv[4]
for i in range(10):
    pending_commit.write("0.0.0-W0-001", [repo + "/0.0.0-W0-001.md"], "m",
                         append_lines={log: f"- p{proc}-{i}\\n"})
"""


def _ticket(repo: Path) -> str:
    return str(repo / f"{_TID}.md")


def _only(repo: Path):
    [(path, data)] = pending_commit.list_markers(cwd=str(repo))
    return path, data


def test_concurrent_writes_keep_every_line(repo, tmp_path_factory):
    script = tmp_path_factory.mktemp("writer") / "writer.py"
    script.write_text(_WRITER)
    log = str(repo / "log.md")
    counts = []
    for _ in range(5):
        procs = [
            subprocess.Popen(
                [sys.executable, str(script), str(_SKILL_DIR), str(repo), log, str(n)]
            )
            for n in range(4)
        ]
        assert [p.wait(timeout=60) for p in procs] == [0, 0, 0, 0]
        path, data = _only(repo)
        counts.append(len(data["append_lines"][log].splitlines()))
        pending_commit.delete(path)
    assert counts == [40] * 5


@pytest.fixture(params=["timeout", "no-filelock"])
def no_lock(request, repo, monkeypatch):
    """取不到鎖的兩條路徑：他人持鎖逾時、filelock 匯不進來。"""
    _write(repo, append={str(repo / "log.md"): "- a\n"})
    path, data = _only(repo)
    holder = None
    if request.param == "timeout":
        from filelock import FileLock

        monkeypatch.setattr(pending_commit, "_LOCK_TIMEOUT", 0.1)
        holder = FileLock(str(path.parent / ".lock"))
        holder.acquire()
    else:
        monkeypatch.setitem(sys.modules, "filelock", None)
    yield path, data
    if holder:
        holder.release()


def test_without_lock_write_still_happens(repo, no_lock, capsys):
    assert _write(repo, message="m2") is True
    assert _only(repo)[1]["message"] == "m2"
    assert "取不到接手標記鎖" in capsys.readouterr().err


def test_without_lock_delete_and_narrow_keep_marker(repo, no_lock, capsys):
    path, data = no_lock
    assert pending_commit.delete(path, expected=data) is False
    assert pending_commit.narrow(path, data, data["paths"], {}) is False
    assert _only(repo)[1] == data
    assert "取不到接手標記鎖" in capsys.readouterr().err


def test_delete_expected_only_when_unchanged(repo):
    _write(repo)
    path, stale = _only(repo)
    _write(repo, message="m2")
    assert pending_commit.delete(path, expected=stale) is False
    assert pending_commit.delete(path, expected=_only(repo)[1]) is True
    assert pending_commit.list_markers(cwd=str(repo)) == []


def test_narrow_only_when_unchanged(repo):
    other = str(repo / "other.md")
    _write(repo, paths=[_ticket(repo), other], append={str(repo / "log.md"): "- a\n"})
    path, stale = _only(repo)
    _write(repo, message="m2")
    assert pending_commit.narrow(path, stale, [other], {}) is False
    assert pending_commit.narrow(path, _only(repo)[1], [other], {}) is True
    data = _only(repo)[1]
    assert data["paths"] == [other]
    assert data["append_lines"] == {}
    assert list(data["content_sha"]) == [other]


def test_added_paths_survive_merge_and_narrow(repo):
    assert pending_commit.write(_TID, [_ticket(repo)], "m", added_paths=[_ticket(repo)])
    _write(repo, message="m2")
    path, data = _only(repo)
    assert data["added_paths"] == [_ticket(repo)]
    assert pending_commit.narrow(path, data, data["paths"], {})
    assert _only(repo)[1]["added_paths"] == [_ticket(repo)]


def test_write_records_content_sha_and_overrides_same_path(repo):
    gone = str(repo / "gone.md")
    _write(repo, paths=[_ticket(repo), gone])
    first = _only(repo)[1]["content_sha"]
    assert first[_ticket(repo)] == hashlib.sha256(b"v1\n").hexdigest()
    assert first[gone] is None
    Path(_ticket(repo)).write_text("v2\n")
    _write(repo)
    sha = _only(repo)[1]["content_sha"][_ticket(repo)]
    assert sha == hashlib.sha256(b"v2\n").hexdigest()


@pytest.mark.parametrize("content", ["", "{}", "not json", "[1]"])
def test_damaged_marker_is_renamed_once(repo, capsys, content):
    directory = repo / ".git" / "ticket-pending"
    directory.mkdir()
    (directory / "bad-commit.json").write_text(content)
    assert pending_commit.list_markers(cwd=str(repo)) == []
    assert "已改名為" in capsys.readouterr().err
    assert (directory / "bad-commit.json.bad").read_text() == content
    assert pending_commit.list_markers(cwd=str(repo)) == []
    assert capsys.readouterr().err == ""


def test_unreadable_by_os_error_is_kept(repo, capsys):
    directory = repo / ".git" / "ticket-pending"
    (directory / "dir-commit.json").mkdir(parents=True)  # 讀取拋 OSError
    assert pending_commit.list_markers(cwd=str(repo)) == []
    assert (directory / "dir-commit.json").exists()
    assert "接手標記讀取失敗" in capsys.readouterr().err


def test_classify_paths(repo):
    names = ["same", "kept", "edited", "removed", "removed_late", "never"]
    paths = {n: str(repo / f"{n}.md") for n in names}
    for n in names[:-1]:
        Path(paths[n]).write_text("v1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "files")
    for n in ("kept", "edited"):
        Path(paths[n]).write_text("v2\n")
    Path(paths["removed"]).unlink()
    _write(repo, paths=list(paths.values()))
    Path(paths["edited"]).write_text("v3\n")
    Path(paths["removed_late"]).unlink()
    committable, recorded, changed = pending_commit.classify_paths(_only(repo)[1])
    assert committable == [paths["kept"], paths["removed"]]
    assert recorded == [paths["same"]]
    assert changed == [paths["edited"], paths["removed_late"]]


def test_classify_without_content_sha_is_committable(repo):
    _write(repo)
    data = _only(repo)[1]
    del data["content_sha"]
    Path(_ticket(repo)).write_text("v2\n")
    assert pending_commit.classify_paths(data) == ([_ticket(repo)], [], [])


def test_settle_after_commit_removes_covered_marker(repo):
    _write(repo)
    pending_commit.settle_after_commit(_TID, [_ticket(repo)])
    assert pending_commit.list_markers(cwd=str(repo)) == []


@pytest.mark.parametrize("case", ["extra-path", "unrecorded-line", "index-sync", "other-ticket"])
def test_settle_after_commit_keeps(repo, case):
    tid = _TID
    if case == "extra-path":
        _write(repo, paths=[_ticket(repo), str(repo / "other.md")])
    elif case == "unrecorded-line":
        _write(repo, append={str(repo / "log.md"): "- a\n"})
    elif case == "index-sync":
        pending_commit.write(_TID, [_ticket(repo)], "", kind=pending_commit.KIND_INDEX_SYNC)
    else:
        _write(repo)
        tid = "0.0.0-W0-999"
    pending_commit.settle_after_commit(tid, [_ticket(repo)])
    assert len(pending_commit.list_markers(cwd=str(repo))) == 1

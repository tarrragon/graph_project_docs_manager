"""新格式票號 `<標籤>-<流水號>` 的取號、子票取號、previous_ids 解析與取號鎖。

一律在暫存 git repo（main 分支加一個 linked worktree）實跑 git，不 mock。
"""

import itertools
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ticket_system.lib import file_lock, paths, ticket_builder, ticket_id_allocator

SKILL_ROOT = Path(__file__).resolve().parents[1]
REPO_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CONFIG")
VERSIONS = ("4.0.0", "4.1.0")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=str(cwd), capture_output=True, text=True, check=True,
    ).stdout


def _tickets_dir(root: Path, version: str) -> Path:
    return paths.get_tickets_dir_under_root(root, version)


def _put(root: Path, version: str, ticket_id: str, frontmatter: str = "", body: str = "") -> Path:
    path = _tickets_dir(root, version) / f"{ticket_id}.md"
    path.write_text(f"---\nid: {ticket_id}\n{frontmatter}---\n{body}", encoding="utf-8")
    return path


def _make_repo(root: Path) -> Path:
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    for version in VERSIONS:
        _tickets_dir(root, version).mkdir(parents=True)
        (_tickets_dir(root, version) / ".gitkeep").touch()
    (root / "CLAUDE.md").touch()
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _enter(monkeypatch, cwd: Path) -> None:
    monkeypatch.chdir(cwd)
    paths.reset_project_root_cache()
    paths.reset_ticket_state_root_cache()


@pytest.fixture(autouse=True)
def _real_root_resolution(monkeypatch):
    """本檔驗證真實的根目錄解析，解除 conftest 注入的隔離根；各測試都在暫存 repo 內執行。"""
    for name in (*REPO_LOCATION_VARS, "CLAUDE_PROJECT_DIR", "TICKET_SYSTEM_TEST_ISOLATION"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    root = _make_repo(tmp_path / "repo")
    _enter(monkeypatch, root)
    return root


@pytest.fixture
def worktree(repo) -> Path:
    path = repo.with_name("linked")
    _git(repo, "worktree", "add", "-q", str(path), "-b", "wt")
    return path


# ---------------------------------------------------------------------------
# 取號鎖
# ---------------------------------------------------------------------------

_WORKER = """
import pathlib, sys, time
from ticket_system.lib import file_lock, ticket_builder
from ticket_system.lib.paths import get_tickets_dir
version, ready, go = sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
tickets_dir = get_tickets_dir(version)
ready.touch()
deadline = time.monotonic() + 60
while not go.exists():
    if time.monotonic() > deadline:
        sys.exit("等不到起跑檔")
    time.sleep(0.005)
for _ in range(5):
    with file_lock.create_id_allocation_lock(tickets_dir):
        seq = ticket_builder.get_next_tagged_seq("K7M")
        ticket_id = ticket_builder.format_tagged_ticket_id("K7M", seq)
        (tickets_dir / f"{ticket_id}.md").write_text(f"---\\nid: {ticket_id}\\n---\\n")
    print(ticket_id)
"""


def _allocate_concurrently(sync_dir: Path, cwds: list) -> list:
    """8 個行程同時各取 5 號並落盤，版本交錯；回傳全部取得的票號。"""
    sync_dir.mkdir()
    go = sync_dir / "go"
    env = {**os.environ, "PYTHONPATH": str(SKILL_ROOT)}
    ready_files = [sync_dir / f"ready-{i}" for i in range(8)]
    workers = [
        subprocess.Popen(
            # i // 2：混用情境以 i 的奇偶分配 cwd，版本須與 cwd 錯開
            [sys.executable, "-c", _WORKER, VERSIONS[i // 2 % 2], str(ready), str(go)],
            cwd=str(cwds[i % len(cwds)]), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for i, ready in enumerate(ready_files)
    ]
    try:
        while not all(ready.exists() for ready in ready_files):
            assert all(w.poll() is None for w in workers), "行程在起跑前結束"
        go.touch()
        results = [w.communicate(timeout=120) for w in workers]
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()
                worker.wait()
    assert [w.returncode for w in workers] == [0] * 8, [err for _, err in results]
    return [ticket_id for out, _ in results for ticket_id in out.split()]


@pytest.mark.parametrize("places", [("main",), ("worktree",), ("main", "worktree")])
def test_concurrent_allocation_across_versions_has_no_duplicates(repo, worktree, tmp_path, places):
    cwds = [{"main": repo, "worktree": worktree}[place] for place in places]
    allocated = []
    for round_no in range(5):
        allocated += _allocate_concurrently(tmp_path / f"sync-{round_no}", cwds)
        expected = [f"K7M-{n:04d}" for n in range(1, 40 * (round_no + 1) + 1)]
        assert sorted(allocated) == expected, f"第 {round_no + 1} 輪"


def test_lock_file_is_shared_by_versions_and_worktrees(repo, worktree, monkeypatch, capsys):
    found = set()
    for cwd in (repo, worktree):
        _enter(monkeypatch, cwd)
        found |= {file_lock._resolve_shared_lock_path(paths.get_tickets_dir(v)) for v in VERSIONS}
    expected = repo.resolve() / ".git" / "ticket-create-locks" / "all-versions.ticket-create.lock"
    assert found == {expected}
    assert "[WARNING]" not in capsys.readouterr().err


def test_lock_degrades_when_tickets_dir_is_outside_project(repo, tmp_path, capsys):
    outside = tmp_path / "outside"
    outside.mkdir()
    lock_path = file_lock._resolve_shared_lock_path(outside)
    assert lock_path == outside / file_lock.CREATE_LOCK_FILENAME
    assert "[WARNING]" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 根票流水號
# ---------------------------------------------------------------------------


def test_format_tagged_ticket_id_pads_to_four_digits():
    assert ticket_builder.format_tagged_ticket_id("K7M", 42) == "K7M-0042"
    assert ticket_builder.format_tagged_ticket_id("K7M", 10000) == "K7M-10000"


def test_next_tagged_seq_counts_only_same_tag(repo):
    _put(repo, "4.0.0", "K7M-0003")
    _put(repo, "4.1.0", "K7M-0012.4")  # 另一版本；子票只取根票流水號
    _put(repo, "4.1.0", "P2X-0050")
    _put(repo, "4.0.0", "4.0.0-W1-900")
    assert ticket_builder.get_next_tagged_seq("K7M") == 13
    assert ticket_builder.get_next_tagged_seq("P2X") == 51
    assert ticket_builder.get_next_tagged_seq("A1A") == 1


def test_next_tagged_seq_continues_past_9999(repo):
    _put(repo, "4.0.0", "K7M-9999")
    assert ticket_builder.get_next_tagged_seq("K7M") == 10000
    _put(repo, "4.1.0", "K7M-10000")
    assert ticket_builder.get_next_tagged_seq("K7M") == 10001


def test_next_tagged_seq_counts_previous_ids(repo):
    _put(repo, "4.1.0", "P2X-0001", "previous_ids:\n- K7M-0020\n")
    _put(repo, "4.0.0", "P2X-0002", "previous_ids: [K7M-0030]\n")
    assert ticket_builder.get_next_tagged_seq("K7M") == 31


# ---------------------------------------------------------------------------
# 只存在於其他來源的票（根票與子票共用）
# ---------------------------------------------------------------------------


def _only_on_main_ref(repo: Path, worktree: Path, ticket_id: str) -> None:
    path = _put(repo, "4.1.0", ticket_id)
    _git(repo, "add", str(path))
    _git(repo, "commit", "-q", "-m", "add")
    path.unlink()


def _only_on_remote_tracking(repo: Path, worktree: Path, ticket_id: str) -> None:
    _only_on_main_ref(repo, worktree, ticket_id)
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "reset", "-q", "--hard", "HEAD~1")


def _only_in_other_worktree(repo: Path, worktree: Path, ticket_id: str) -> None:
    _put(worktree, "4.1.0", ticket_id)


def _only_in_other_version(repo: Path, worktree: Path, ticket_id: str) -> None:
    _put(repo, "4.1.0", ticket_id)


SOURCES = [
    _only_on_main_ref, _only_on_remote_tracking, _only_in_other_worktree, _only_in_other_version,
]


@pytest.mark.parametrize("place", SOURCES)
def test_next_tagged_seq_sees_every_source(repo, worktree, place):
    place(repo, worktree, "K7M-0007")
    assert ticket_builder.get_next_tagged_seq("K7M") == 8


@pytest.mark.parametrize("parent_id", ["K7M-0001", "4.0.0-W1-001"])
@pytest.mark.parametrize("place", SOURCES)
def test_next_child_seq_sees_every_source(repo, worktree, place, parent_id):
    place(repo, worktree, f"{parent_id}.7")
    assert ticket_builder.get_next_child_seq(parent_id) == 8


def test_next_child_seq_of_tagged_parent_uses_direct_children_only(repo):
    _put(repo, "4.0.0", "K7M-0001")
    _put(repo, "4.0.0", "K7M-0001.1")
    _put(repo, "4.1.0", "K7M-0001.2")
    _put(repo, "4.1.0", "K7M-0001.2.9")
    _put(repo, "4.0.0", "P2X-0001", "previous_ids:\n- K7M-0001.5\n")
    assert ticket_builder.get_next_child_seq("K7M-0001") == 6
    assert ticket_builder.get_next_child_seq("K7M-0001.2") == 10
    assert ticket_builder.get_next_child_seq("K7M-0002") == 1


# ---------------------------------------------------------------------------
# previous_ids 解析
# ---------------------------------------------------------------------------

_BODY_BLOCK = "\nprevious_ids:\n- K7M-9000\n"
_BODY_FLOW = "\nprevious_ids: [K7M-9000]\n"


@pytest.mark.parametrize("frontmatter, body, expected", [
    ("previous_ids: [K7M-0005, '4.0.0-W1-009']\n", "", ["K7M-0005", "4.0.0-W1-009"]),
    ("previous_ids:\n- K7M-0005\n- '4.0.0-W1-009'\ntype: IMP\n", "", ["K7M-0005", "4.0.0-W1-009"]),
    ("previous_ids: []\n", "\n- K7M-9000\n", []),
    ("previous_ids:\n- K7M-0005\n", "\n- K7M-9000\n", ["K7M-0005"]),
    ("", _BODY_BLOCK, []),
    ("", _BODY_FLOW, []),
])
def test_read_previous_ids(repo, frontmatter, body, expected):
    path = _put(repo, "4.0.0", "P2X-0001", frontmatter, body)
    assert ticket_builder._read_previous_ids(path) == expected


# ---------------------------------------------------------------------------
# 環境變數指向別的 repo
# ---------------------------------------------------------------------------


def test_inherited_git_dir_does_not_change_sources(repo, tmp_path, monkeypatch):
    other = _make_repo(tmp_path / "other")
    for ticket_id in ("K7M-0500", "K7M-0001.50"):
        _put(other, "4.0.0", ticket_id)
    _git(other, "add", "-A")
    _git(other, "commit", "-q", "-m", "add")
    _git(other, "update-ref", "refs/remotes/origin/main", "HEAD")
    for ticket_id in ("K7M-0007", "K7M-0001.7"):
        _only_on_main_ref(repo, repo, ticket_id)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    _enter(monkeypatch, repo)
    assert ticket_builder.get_next_tagged_seq("K7M") == 8
    assert ticket_builder.get_next_child_seq("K7M-0001") == 8


def test_git_env_falls_back_when_module_is_unavailable(repo, monkeypatch):
    _only_on_main_ref(repo, repo, "K7M-0007")
    monkeypatch.setattr(ticket_builder, "load_claude_lib", lambda name: None)
    assert ticket_builder.get_next_tagged_seq("K7M") == 8


# ---------------------------------------------------------------------------
# 發號函式
# ---------------------------------------------------------------------------


@pytest.fixture
def real_tag(request, monkeypatch):
    """還原 conftest 換掉的取標籤函式。"""
    root_conftest = request.config.pluginmanager.get_plugin(str(SKILL_ROOT / "conftest.py"))
    monkeypatch.setattr(
        ticket_id_allocator, "load_ticket_tag", root_conftest.REAL_LOAD_TICKET_TAG)


def test_iter_root_ticket_ids_starts_after_max(repo, real_tag):
    _git(repo, "config", "--local", "ticket.idTag", "K7M")
    _put(repo, "4.1.0", "K7M-0041")
    ids = ticket_id_allocator.iter_root_ticket_ids("create")
    assert list(itertools.islice(ids, 2)) == ["K7M-0042", "K7M-0043"]


def test_iter_root_ticket_ids_uses_fixed_tag_by_default(repo):
    assert next(ticket_id_allocator.iter_root_ticket_ids("create")) == "T9T-0001"


def test_iter_root_ticket_ids_reports_unavailable_tag(tmp_path, monkeypatch, capsys, real_tag):
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(plain))
    _enter(monkeypatch, plain)
    assert ticket_id_allocator.iter_root_ticket_ids("create") is None
    assert "TICKET_TAG_UNAVAILABLE" in capsys.readouterr().out


def test_missing_tag_module_is_reported(repo, monkeypatch, capsys, real_tag):
    monkeypatch.setattr(ticket_id_allocator, "load_claude_lib", lambda name: None)
    assert ticket_id_allocator.iter_root_ticket_ids("create") is None
    out = capsys.readouterr().out
    assert "TICKET_TAG_UNAVAILABLE" in out and "sync-pull" in out

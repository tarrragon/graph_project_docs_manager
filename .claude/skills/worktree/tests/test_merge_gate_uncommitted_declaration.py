"""宣告檔在主 checkout 磁碟上、但 HEAD 沒有時，合併閘門擋下。

全部在 tmp_path 的拋棄式 repo 上跑真實 MergeGate 與 merge_branch_cas，套件執行器注入假的。
"""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import merge_cas as mc  # noqa: E402
import merge_gate as mg  # noqa: E402
import worktree_manager as wm  # noqa: E402

DECL = mg.DECLARATION_PATH
DECL_TEXT = "suites:\n  app:\n    prefixes: [src/]\n    command: [run-app-tests]\n"
NOT_FOUND = "未找到專案宣告"
REMEDY = "在合併目標分支（通常是 main）提交宣告檔"


def git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def write(repo, name, text):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def commit_file(repo, name, text, msg):
    write(repo, name, text)
    git(repo, "add", name)
    git(repo, "commit", "-m", msg)


@pytest.fixture
def make_repo(tmp_path, monkeypatch):
    """main 上一個基準 commit；feat 分支改 changed 指定的檔。"""
    monkeypatch.setattr(mc, "_sleep", lambda _s: None)

    def build(changed="src/code.txt"):
        r = tmp_path / "repo"
        r.mkdir()
        git(r, "init", "-b", "main")
        git(r, "config", "user.email", "t@example.com")
        git(r, "config", "user.name", "t")
        commit_file(r, "src/code.txt", "base\n", "base code")
        commit_file(r, "docs/note.md", "base\n", "base doc")
        git(r, "checkout", "-b", "feat")
        commit_file(r, changed, "feat\n", "feat edit")
        git(r, "checkout", "main")
        monkeypatch.chdir(r)
        monkeypatch.setattr(wm, "get_project_root", lambda: str(r))
        monkeypatch.setattr(wm, "get_worktree_list", lambda: [])
        return r

    return build


def red_runner(calls):
    def run(argv, cwd):
        calls.append(argv)
        return 1, "FAILED t::x\n"

    return run


def ignored(repo):
    commit_file(repo, ".gitignore", "/.claude/\n", "ignore claude")
    write(repo, DECL, DECL_TEXT)


def untracked(repo):
    write(repo, DECL, DECL_TEXT)


def staged(repo):
    write(repo, DECL, DECL_TEXT)
    git(repo, "add", DECL)


STATES = [ignored, untracked, staged]


@pytest.mark.parametrize("changed", ["src/code.txt", "docs/note.md"], ids=["code", "docs-only"])
@pytest.mark.parametrize("state", STATES, ids=lambda f: f.__name__)
def test_uncommitted_declaration_blocks_merge(make_repo, capsys, state, changed):
    repo = make_repo(changed)
    state(repo)
    old = git(repo, "rev-parse", "main")
    calls = []

    rc = wm.cmd_merge(None, branch="feat", gate_runner=red_runner(calls))

    out = capsys.readouterr().out
    assert rc != 0
    assert git(repo, "rev-parse", "main") == old
    assert REMEDY in out
    assert NOT_FOUND not in out
    assert calls == []


def test_blocked_result_cause_is_declaration(make_repo):
    repo = make_repo()
    untracked(repo)
    head, feat = git(repo, "rev-parse", "main"), git(repo, "rev-parse", "feat")

    result = mg.MergeGate(str(repo), red_runner([]))(feat, "main", head, 1)

    assert not result.passed
    assert result.cause == mc.CAUSE_DECLARATION


def test_unreadable_head_blocks(make_repo):
    repo = make_repo()
    untracked(repo)
    head, feat = git(repo, "rev-parse", "main"), git(repo, "rev-parse", "feat")
    git(repo, "symbolic-ref", "HEAD", "refs/heads/does-not-exist")

    result = mg.MergeGate(str(repo), red_runner([]))(feat, "main", head, 1)

    assert not result.passed
    assert REMEDY in result.reason


def test_git_failure_counts_as_uncommitted(make_repo, monkeypatch):
    repo = make_repo()
    untracked(repo)

    def boom(args, cwd):
        raise subprocess.TimeoutExpired(args, 1)

    monkeypatch.setattr(mg, "_git", boom)

    assert mg._declaration_uncommitted(str(repo))


def test_main_checkout_on_other_branch_with_untracked_declaration_blocks(make_repo):
    repo = make_repo()
    base, feat = git(repo, "rev-parse", "main"), git(repo, "rev-parse", "feat")
    git(repo, "checkout", "-b", "other")
    untracked(repo)

    result = mg.MergeGate(str(repo), red_runner([]))(feat, "main", base, 1)

    assert not result.passed
    assert "合併目標分支" in result.reason


def test_committed_declaration_runs_suite(make_repo, capsys):
    repo = make_repo()
    git(repo, "checkout", "main")
    commit_file(repo, DECL, DECL_TEXT, "declare")
    old = git(repo, "rev-parse", "main")
    calls = []

    rc = wm.cmd_merge(None, branch="feat", gate_runner=red_runner(calls))

    assert rc != 0
    assert git(repo, "rev-parse", "main") == old
    assert calls, "宣告的套件必須實跑"
    assert REMEDY not in capsys.readouterr().out


def test_no_declaration_anywhere_still_merges_with_info(make_repo, capsys):
    repo = make_repo()
    old = git(repo, "rev-parse", "main")

    rc = wm.cmd_merge(None, branch="feat", gate_runner=red_runner([]))

    out = capsys.readouterr().out
    assert rc == 0
    assert git(repo, "rev-parse", "main") != old
    assert NOT_FOUND in out
    assert REMEDY not in out


def test_head_has_declaration_but_target_does_not(make_repo, capsys):
    repo = make_repo()
    feat = git(repo, "rev-parse", "feat")  # 早於宣告，內容沒有宣告檔
    base = git(repo, "rev-parse", "main")
    commit_file(repo, DECL, DECL_TEXT, "declare")

    result = mg.MergeGate(str(repo), red_runner([]))(feat, "release", base, 1)

    assert result.passed
    assert NOT_FOUND in capsys.readouterr().out

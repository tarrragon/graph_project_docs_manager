"""
原生 reference-transaction 守衛放行「只停止追蹤框架檔」的端到端測試。

每個案例在拋棄式專案（複製本框架內容、安裝真正的原生 hook、只追蹤少量框架檔）
於 main 實際 `git commit`。放行條件：同一提交對 .claude/ 只有停止追蹤與帶工具標頭
的忽略清單，被移除的檔在磁碟上且內容不變。
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CLAUDE_DIR = Path(__file__).resolve().parent.parent.parent

OWN_HOOK = ".claude/hooks/own-hook.py"
OWN_RULE = ".claude/rules/own-rule.md"
OWN_VERSION = ".claude/VERSION"
TRACKED = [OWN_HOOK, OWN_RULE, OWN_VERSION]
# 專案自建檔：清單以 `!` 例外排除，停止追蹤時不得放行
PROJECT_HOOK = ".claude/hooks/project-hook.py"
IGNORE_FILE = ".claude/.gitignore"
# 比照真實清單：目錄條目加自建檔例外
IGNORE_BODY = (
    "# claude-framework test\n"
    "/hooks/*\n"
    "!/hooks/project-hook.py\n"
    "/rules/*\n"
    "/VERSION\n"
)
TAIL_TITLE = "[停止追蹤框架檔] 未放行"
_REASON_NOT_COVERED = "忽略清單沒有這個檔，可能是專案自建檔"


def _env():
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CLAUDE_"))}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_EDITOR="true",
        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
    )
    return env


class Project:
    def __init__(self, root: Path):
        self.root = root

    def git(self, *args, check=True):
        r = subprocess.run(["git", *args], cwd=str(self.root), capture_output=True,
                           text=True, env=_env(), timeout=120)
        if check:
            assert r.returncode == 0, r.stderr
        return r

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def stage(self, rel, text):
        self.write(rel, text)
        self.git("add", "-f", "--", rel)

    def stage_untrack(self, header=IGNORE_BODY):
        """遷移提交的內容：停止追蹤框架檔、加忽略清單與 .worktreeinclude。"""
        self.git("rm", "-r", "-q", "--cached", "--", *TRACKED)
        self.stage(IGNORE_FILE, header)
        self.stage(".worktreeinclude", ".claude/**\n")

    def commit(self, *extra):
        return self.git("commit", "-q", "-m", "change", *extra, check=False)

    def logs(self):
        log_dir = self.root / ".claude" / "hook-logs" / "git-ref-transaction-content-guard"
        return "".join(p.read_text(encoding="utf-8") for p in sorted(log_dir.glob("*.log")))


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    root = tmp_path_factory.mktemp("untrack") / "project"
    shutil.copytree(CLAUDE_DIR, root / ".claude", ignore=shutil.ignore_patterns(
        "tests", "__pycache__", "hook-logs", "worktrees", "node_modules", ".venv",
        # 守衛不讀的大型文件目錄不複製，縮短每個案例的複製時間
        "error-patterns", "methodologies", "pm-rules", "agents", ".gitignore"))
    project = Project(root)
    project.git("init", "-q", "-b", "main")
    project.write(OWN_HOOK, "print('own')\n")
    project.write(OWN_RULE, "rule line one\nrule line two\n")
    project.write("src/app.py", "print('app')\n")
    project.write(PROJECT_HOOK, "print('project')\n")
    project.git("add", "--", *TRACKED, PROJECT_HOOK, "src/app.py")
    project.git("commit", "-q", "-m", "base")
    installer = root / ".claude" / "hooks" / "git-ref-transaction-guard-install-hook.py"
    r = subprocess.run([sys.executable, str(installer)], cwd=str(root), env=_env(),
                       capture_output=True, text=True, timeout=120)
    assert (root / ".git" / "hooks" / "reference-transaction").is_file(), r.stderr
    return root


@pytest.fixture()
def project(template, tmp_path):
    root = tmp_path / "project"
    shutil.copytree(template, root, symlinks=True,
                    ignore=shutil.ignore_patterns("hook-logs"))
    return Project(root)


def _assert_allowed(project, result):
    assert result.returncode == 0, result.stderr[-3000:]
    # 守衛內部例外是 fail-open，只看結束碼分不出「判定放行」與「守衛壞了」
    assert "內部錯誤" not in result.stderr, result.stderr[-3000:]
    assert "只停止追蹤 %d 個框架檔" % len(TRACKED) in project.logs()
    for rel in TRACKED:
        assert (project.root / rel).is_file()
        assert project.git("ls-files", "--", rel).stdout == ""


def _assert_blocked(result):
    assert result.returncode != 0
    assert "ref 寫入被阻擋" in result.stderr, result.stderr[-3000:]


def _tail(result):
    assert TAIL_TITLE in result.stderr, result.stderr[-3000:]
    return result.stderr[result.stderr.index(TAIL_TITLE):]


# ---- 放行 ----

def test_guard_is_live_in_scratch_project(project):
    project.stage("src/app.py", "print('changed')\n")
    _assert_blocked(project.commit())


def test_untrack_commit_allowed_and_files_stay(project):
    project.stage_untrack()
    _assert_allowed(project, project.commit())


def test_untrack_later_with_recursive_rm_of_whole_framework(project):
    project.stage(IGNORE_FILE, IGNORE_BODY)
    assert project.commit().returncode == 0
    project.git("rm", "-r", "-q", "--cached", ".claude")
    project.git("add", "-f", IGNORE_FILE, PROJECT_HOOK)
    _assert_allowed(project, project.commit())


def test_amend_producing_untrack_commit_allowed(project):
    project.stage("docs/note.md", "note\n")
    assert project.commit().returncode == 0
    project.stage_untrack()
    _assert_allowed(project, project.commit("--amend"))


def test_untrack_commit_made_during_rebase_allowed(project):
    project.stage("docs/note.md", "note\n")
    assert project.commit().returncode == 0
    script = project.root.parent / "untrack.sh"
    script.write_text(
        "set -e\n"
        f"git rm -r -q --cached -- {' '.join(TRACKED)}\n"
        f"printf '{IGNORE_BODY.encode('unicode_escape').decode()}' > {IGNORE_FILE}\n"
        f"git add -f {IGNORE_FILE}\n"
        "git commit -q -m untrack\n", encoding="utf-8")
    r = project.git("rebase", "-q", "--force-rebase", "-x", f"sh {script}", "HEAD~1",
                    check=False)
    _assert_allowed(project, r)


def test_crlf_only_difference_allowed_with_autocrlf(project):
    project.git("config", "core.autocrlf", "true")
    project.stage_untrack()
    project.write(OWN_RULE, "rule line one\r\nrule line two\r\n")
    _assert_allowed(project, project.commit())


def test_worktreeinclude_only_commit_allowed(project):
    project.stage(".worktreeinclude", ".claude/**\n")
    r = project.commit()
    assert r.returncode == 0, r.stderr[-3000:]


# ---- 應擋仍擋 ----

def test_real_deletion_of_own_hook_blocked(project):
    project.git("rm", "-q", PROJECT_HOOK)
    _assert_blocked(project.commit())


# ---- 忽略清單涵蓋判定 ----

def test_excepted_project_hook_untracked_blocked(project):
    project.stage_untrack()
    project.git("rm", "-q", "--cached", PROJECT_HOOK)
    r = project.commit()
    _assert_blocked(r)
    assert f"{PROJECT_HOOK}（{_REASON_NOT_COVERED}）" in _tail(r)


def test_covered_only_by_root_gitignore_blocked(project):
    rel = ".claude/notes/root-only.md"
    project.stage(rel, "note\n")
    assert project.commit().returncode == 0
    project.stage_untrack()
    project.stage(".gitignore", f"{rel}\n")
    project.git("rm", "-q", "--cached", rel)
    r = project.commit()
    _assert_blocked(r)
    assert f"{rel}（{_REASON_NOT_COVERED}）" in _tail(r)


def test_disk_ignore_file_differs_from_commit_blocked(project):
    project.stage_untrack()
    project.write(IGNORE_FILE, IGNORE_BODY + "/notes/*\n")
    r = project.commit()
    _assert_blocked(r)
    assert "忽略清單與提交內容不同" in _tail(r)


def test_covered_non_ascii_name_with_space_allowed(project):
    rel = ".claude/rules/中文 規則.md"
    project.stage(rel, "rule\n")
    assert project.commit().returncode == 0
    project.stage_untrack()
    project.git("rm", "-q", "--cached", rel)
    r = project.commit()
    assert r.returncode == 0, r.stderr[-3000:]
    assert "內部錯誤" not in r.stderr
    assert "只停止追蹤 %d 個框架檔" % (len(TRACKED) + 1) in project.logs()
    assert (project.root / rel).is_file()


def test_modify_core_py_blocked(project):
    project.stage(OWN_HOOK, "print('edited')\n")
    r = project.commit()
    _assert_blocked(r)
    assert TAIL_TITLE not in r.stderr


def test_add_core_py_blocked(project):
    project.stage(".claude/hooks/new-hook.py", "print('new')\n")
    _assert_blocked(project.commit())


def test_content_differs_blocked(project):
    project.stage_untrack()
    project.write(OWN_HOOK, "print('edited')\n")
    r = project.commit()
    _assert_blocked(r)
    assert f"{OWN_HOOK}（磁碟內容與原本追蹤的不同）" in _tail(r)


def test_crlf_difference_blocked_without_autocrlf(project):
    project.stage_untrack()
    project.write(OWN_HOOK, "print('own')\r\n")
    r = project.commit()
    _assert_blocked(r)
    assert f"{OWN_HOOK}（磁碟內容與原本追蹤的不同）" in _tail(r)


@pytest.mark.parametrize("make_link", [False, True], ids=["missing", "symlink"])
def test_file_not_on_disk_blocked(project, make_link):
    project.stage_untrack()
    path = project.root / OWN_HOOK
    copy = project.root.parent / "copy.py"
    shutil.move(str(path), str(copy))
    if make_link:
        path.symlink_to(copy)
    r = project.commit()
    _assert_blocked(r)
    assert f"{OWN_HOOK}（磁碟上沒有這個檔）" in _tail(r)


@pytest.mark.parametrize("rel", [
    ".claude/hooks/new-hook.py",
    ".claude/project-integration/note.md",
])
def test_mixed_with_other_framework_change_blocked(project, rel):
    project.stage_untrack()
    project.stage(rel, "print('new')\n")
    r = project.commit()
    _assert_blocked(r)
    tail = _tail(r)
    assert f"{rel}（同一提交有新增或修改）" in tail
    # 整個提交不放行：本來可放行的刪除項照一般規則列為違規
    assert OWN_HOOK in r.stderr[:r.stderr.index(TAIL_TITLE)]


def test_mixed_with_product_file_blocked(project):
    project.stage_untrack()
    project.stage("src/app.py", "print('changed')\n")
    r = project.commit()
    _assert_blocked(r)
    assert "src/app.py" in r.stderr
    assert OWN_HOOK not in r.stderr
    assert TAIL_TITLE not in r.stderr


def test_ignore_file_without_header_blocked(project):
    project.stage_untrack(header="*\n!.gitignore\n")
    r = project.commit()
    _assert_blocked(r)
    assert TAIL_TITLE not in r.stderr


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="需要 POSIX 非 root 才能製造讀取失敗")
def test_unreadable_file_blocked_as_undeterminable(project):
    project.stage_untrack()
    path = project.root / OWN_HOOK
    path.chmod(0)
    try:
        r = project.commit()
    finally:
        path.chmod(0o644)
    _assert_blocked(r)
    assert "無法判定：" in _tail(r)


# ---- 判定函式的異常分支（hash 筆數不符、git 失敗）----

def _load_module():
    sys.path.insert(0, str(CLAUDE_DIR))
    from lib import framework_untrack

    return framework_untrack


def test_hash_count_mismatch_is_undeterminable(project, monkeypatch):
    module = _load_module()
    project.stage_untrack()
    tree = project.git("write-tree").stdout.strip()
    sha = project.git("commit-tree", tree, "-p", "HEAD", "-m", "n").stdout.strip()
    real_git = module._git

    def short_hash(args, root, stdin=None, **kwargs):
        out = real_git(args, root, stdin, **kwargs)
        return out[:41] if args[0] == "hash-object" else out

    monkeypatch.setattr(module, "_git", short_hash)
    allowed, reasons = module.untrack_only(project.root, "HEAD", sha)
    assert allowed == set()
    assert reasons and reasons[0].startswith("無法判定：")


@pytest.mark.parametrize("output", [None, b""], ids=["command-failed", "count-mismatch"])
def test_check_ignore_failure_is_undeterminable(project, monkeypatch, output):
    module = _load_module()
    project.stage_untrack()
    tree = project.git("write-tree").stdout.strip()
    sha = project.git("commit-tree", tree, "-p", "HEAD", "-m", "n").stdout.strip()
    real_git = module._git

    def broken(args, root, stdin=None, **kwargs):
        if args[0] != "check-ignore":
            return real_git(args, root, stdin, **kwargs)
        if output is None:
            raise RuntimeError("git check-ignore 結束碼 128")
        return output

    monkeypatch.setattr(module, "_git", broken)
    allowed, reasons = module.untrack_only(project.root, "HEAD", sha)
    assert allowed == set()
    assert reasons and reasons[0].startswith("無法判定：")


def test_git_failure_is_undeterminable(project):
    allowed, reasons = _load_module().untrack_only(project.root, "HEAD", "0" * 39 + "1")
    assert allowed == set()
    assert reasons and reasons[0].startswith("無法判定：")


def test_reason_list_is_capped():
    text = _load_module().format_rejection([f"f{i}" for i in range(23)])
    assert "  - f19\n" in text and "f20" not in text
    assert "…另有 3 項" in text

"""拉取後框架仍缺檔時：結束碼 1、列出缺檔與補法、不推進基準點。

以子行程執行真實腳本；clone 以 GIT_CONFIG_* 的 url.insteadOf 導到本機假上游，不連網。
"""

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

from lib.sync_pull_audit import find_unexplained_missing  # noqa: E402
from lib.sync_pull_merge import REPO_URL  # noqa: E402

SUCCESS = "成功拉取"
FRAMEWORK = {
    "VERSION": "1.0.0\n",
    "hooks/a.py": "A = 1\n",
    "hooks/b.py": "B = 1\n",
    "rules/x.md": "v1\n",
    "skills/foo/SKILL.md": "foo\n",
    "skills/bar/SKILL.md": "bar\n",
}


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


class Sandbox:
    """假上游（v1、v2 兩版）與一個本地專案。"""

    def __init__(self, tmp_path: Path, extra: dict[str, str] | None = None) -> None:
        self.tmp = tmp_path
        self.upstream = tmp_path / "upstream"
        self.upstream.mkdir()
        git(self.upstream, "init", "-q")
        self.files = {**FRAMEWORK, **(extra or {})}
        write(self.upstream, self.files)
        self.v1 = commit(self.upstream)
        write(self.upstream, {"rules/x.md": "v2\n"})
        self.v2 = commit(self.upstream)
        self.project = tmp_path / "project"
        (self.project / ".claude").mkdir(parents=True)
        git(self.project, "init", "-q")

    @property
    def claude(self) -> Path:
        return self.project / ".claude"

    def install(self, omit: tuple[str, ...] = (), base: bool = True) -> None:
        """安裝 v1 框架（略過 omit 指定的前綴）並提交。"""
        write(
            self.claude,
            {k: v for k, v in self.files.items() if not k.startswith(omit or ("\0",))},
        )
        if base:
            self.set_base(self.v1)
        commit(self.project)

    def set_base(self, sha: str) -> None:
        write(self.claude, {"sync-base.json": json.dumps({"last_synced_base_sha": sha})})

    def base_sha(self) -> str | None:
        path = self.claude / "sync-base.json"
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8")).get("last_synced_base_sha")

    def pull(self, project: Path | None = None, path_prefix: Path | None = None):
        env = {
            **os.environ,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{self.upstream}.insteadOf",
            "GIT_CONFIG_VALUE_0": REPO_URL,
            "SKILL_SYNC_REPO": str(self.tmp / "no-skill-repo"),
            "TMPDIR": str(self.tmp),
        }
        if path_prefix:
            env["PATH"] = f"{path_prefix}{os.pathsep}{env['PATH']}"
        result = subprocess.run(
            [sys.executable, str(SCRIPT)],
            cwd=project or self.project,
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
        )
        result.stdout = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)
        return result


def failure_block(stdout: str) -> str:
    """自「拉取失敗」起到輸出結尾。"""
    assert "拉取失敗" in stdout, stdout
    return stdout[stdout.index("拉取失敗") :].rstrip("\n")


def assert_passed(result) -> None:
    assert result.returncode == 0, result.stdout + result.stderr
    assert SUCCESS in result.stdout
    assert "拉取失敗" not in result.stdout


def assert_failed(result) -> None:
    assert result.returncode == 1, result.stdout + result.stderr
    assert SUCCESS not in result.stdout


# ---- 失敗輸入 ----


def test_base_present_but_framework_absent(tmp_path):
    """框架未納入版控：直接裝入。"""
    box = Sandbox(tmp_path)
    box.set_base(box.v1)
    commit(box.project)

    result = box.pull()

    assert_passed(result)
    assert (box.claude / "VERSION").read_text(encoding="utf-8") == FRAMEWORK["VERSION"]
    assert box.base_sha() == box.v2


def test_tracked_project_with_base_but_missing_framework_fails(tmp_path):
    """納入版控（追蹤了框架檔）而缺 VERSION 等檔：仍失敗且不推進基準點。"""
    box = Sandbox(tmp_path)
    write(box.claude, {"hooks/a.py": FRAMEWORK["hooks/a.py"]})
    box.set_base(box.v1)
    commit(box.project)
    before = (box.claude / "sync-base.json").read_bytes()

    result = box.pull()

    assert_failed(result)
    assert (box.claude / "sync-base.json").read_bytes() == before
    assert re.search(r"框架缺 \d+ 個檔", result.stdout)
    assert "  + VERSION" in result.stdout
    assert "處置：" in result.stdout


def test_new_clone_after_untracking_framework(tmp_path):
    box = Sandbox(tmp_path)
    box.install(base=False)
    git(box.project, "rm", "-rq", "--cached", ".claude")
    write(box.project, {".gitignore": ".claude/\n"})
    commit(box.project)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(box.project), str(clone))
    (clone / ".claude").mkdir()

    result = box.pull(project=clone)

    assert_passed(result)
    claude = clone / ".claude"
    assert (claude / "VERSION").read_text(encoding="utf-8") == FRAMEWORK["VERSION"]
    base = json.loads((claude / "sync-base.json").read_text(encoding="utf-8"))
    assert base["last_synced_base_sha"] == box.v2


def test_new_clone_of_tracked_project_with_untracked_version_fails(tmp_path):
    """納入版控而部分框架檔停止追蹤：新 clone 仍失敗、不寫基準點。"""
    box = Sandbox(tmp_path)
    write(box.claude, {"rules/x.md": "v2\n"})
    box.install(omit=("rules/x.md",), base=False)
    git(box.project, "rm", "-q", "--cached", ".claude/VERSION", ".claude/hooks/b.py")
    write(box.project, {".gitignore": ".claude/hooks/b.py\n"})
    git(box.project, "add", ".gitignore")
    git(box.project, "commit", "-qm", "untrack")  # VERSION 未追蹤也未忽略
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(box.project), str(clone))

    result = box.pull(project=clone)

    assert_failed(result)
    assert "框架缺 2 個檔" in result.stdout
    assert "  + VERSION" in result.stdout
    assert "  + hooks/b.py" in result.stdout
    assert not (clone / ".claude" / "sync-base.json").exists()


def test_never_tracked_missing_file_then_restored(tmp_path):
    box = Sandbox(tmp_path)
    box.install(omit=("hooks/b.py",))

    failed = box.pull()

    assert_failed(failed)
    assert "  + hooks/b.py" in failed.stdout
    assert box.base_sha() == box.v1

    write(box.claude, {"hooks/b.py": FRAMEWORK["hooks/b.py"]})
    commit(box.project)

    assert_passed(box.pull())
    assert box.base_sha() == box.v2


# ---- 對照：應通過 ----


def _complete(box: Sandbox) -> None:
    box.install()


def _committed_deletion(box: Sandbox) -> None:
    box.install()
    git(box.project, "rm", "-rq", ".claude/hooks/b.py", ".claude/skills/bar")
    commit(box.project)


def _local_rename(box: Sandbox) -> None:
    box.install()
    git(box.project, "mv", ".claude/hooks/b.py", ".claude/hooks/b_local.py")
    commit(box.project)


def _skills_select(box: Sandbox) -> None:
    write(box.claude, {"sync-skills.yaml": "mode: select\ninclude:\n  - foo\n"})
    box.install(omit=("skills/bar/",))


def _preserve_listed(box: Sandbox) -> None:
    write(box.claude, {"sync-preserve.yaml": "preserve:\n  - hooks/b.py\n"})
    box.install(omit=("hooks/b.py",))


def _override_skill(box: Sandbox) -> None:
    write(box.claude, {"skills/bar/.skill-sync-override": ""})
    box.install(omit=("skills/bar/",))


def _case_only(box: Sandbox) -> None:
    write(box.claude, {"hooks/B.py": FRAMEWORK["hooks/b.py"]})
    box.install(omit=("hooks/b.py",))


@pytest.mark.parametrize(
    "arrange",
    [
        _complete,
        _committed_deletion,
        _local_rename,
        _skills_select,
        _preserve_listed,
        _override_skill,
        _case_only,
    ],
)
def test_explained_absence_passes(tmp_path, arrange):
    box = Sandbox(tmp_path)
    arrange(box)

    assert_passed(box.pull())
    assert box.base_sha() == box.v2


def test_renumbered_pattern_passes_twice(tmp_path):
    box = Sandbox(tmp_path)
    box.install()
    write(box.claude, {"error-patterns/process-compliance/PC-001-local.md": "l\n"})
    commit(box.project)
    write(box.upstream, {"error-patterns/process-compliance/PC-001-remote.md": "r\n"})
    head = commit(box.upstream)

    first = box.pull()
    assert_passed(first)
    assert box.base_sha() == head
    renumbered = list(box.claude.rglob("PC-*-remote.md"))
    assert [p.name for p in renumbered] != ["PC-001-remote.md"], first.stdout
    commit(box.project)

    assert_passed(box.pull())


# ---- 合併提交內的刪除 ----


def _delete_in_merge_commit(box: Sandbox, rel: str) -> None:
    """兩分支分歧後合併，於合併提交內刪除 rel。"""
    main = git(box.project, "branch", "--show-current")
    git(box.project, "checkout", "-qb", "side")
    write(box.project, {"side.txt": "s\n"})
    commit(box.project)
    git(box.project, "checkout", "-q", main)
    write(box.project, {"main.txt": "m\n"})
    commit(box.project)
    git(box.project, "merge", "-q", "--no-commit", "--no-ff", "side")
    git(box.project, "rm", "-q", rel)
    git(box.project, "commit", "-qm", "merge")


def test_deletion_inside_merge_commit_passes(tmp_path):
    box = Sandbox(tmp_path)
    box.install()
    _delete_in_merge_commit(box, ".claude/hooks/b.py")

    assert_passed(box.pull())
    assert box.base_sha() == box.v2


def test_never_tracked_missing_file_fails_despite_merge_history(tmp_path):
    box = Sandbox(tmp_path)
    box.install(omit=("hooks/a.py",))
    _delete_in_merge_commit(box, ".claude/hooks/b.py")

    result = box.pull()

    assert_failed(result)
    assert "框架缺 1 個檔" in result.stdout
    assert "  + hooks/a.py" in result.stdout
    assert box.base_sha() == box.v1


# ---- git 歷史讀不到 ----


def _git_log_fails(tmp_path: Path) -> Path:
    """PATH 前置的 git 包裝：只讓刪除紀錄查詢失敗。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    wrapper = bin_dir / "git"
    wrapper.write_text(
        '#!/bin/sh\ncase "$*" in *--diff-filter=D*) exit 128;; esac\n'
        f'exec {shutil.which("git")} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return bin_dir


@pytest.mark.parametrize("mode", ["shallow", "git-log-fails"])
@pytest.mark.parametrize("version_missing", [False, True])
def test_unreadable_history(tmp_path, mode, version_missing):
    box = Sandbox(tmp_path)
    box.install()
    gone = [".claude/hooks/b.py"] + ([".claude/VERSION"] if version_missing else [])
    git(box.project, "rm", "-q", *gone)
    commit(box.project)
    project, prefix = box.project, None
    if mode == "shallow":
        project = tmp_path / "shallow"
        git(tmp_path, "clone", "-q", "--depth", "1", f"file://{box.project}", str(project))
    else:
        prefix = _git_log_fails(tmp_path)

    result = box.pull(project=project, path_prefix=prefix)

    if version_missing:
        assert_failed(result)
    else:
        assert_passed(result)
        assert re.search(r"\[WARNING\].*1 個", result.stderr), result.stderr


# ---- 訊息逐字 ----


def test_message_when_version_present(tmp_path):
    box = Sandbox(tmp_path)
    box.install(omit=("hooks/b.py",))

    result = box.pull()

    backup = next(tmp_path.glob("claude-backup-*"))
    assert failure_block(result.stdout) == (
        "拉取失敗：框架缺 1 個檔，未推進基準點（sync-base.json 未更動）。\n"
        "  + hooks/b.py\n"
        "處置：不要的檔列進 .claude/sync-preserve.yaml；要的檔自上游 "
        f"{box.v2[:12]} 複製進 .claude/。把 .claude/ 的變更提交後重跑本命令。\n"
        f"備份位置: {backup}"
    )


def test_message_when_version_missing_and_list_truncated(tmp_path):
    extra = {f"rules/n{i:02d}.md": "n\n" for i in range(50)}
    box = Sandbox(tmp_path, extra=extra)
    box.set_base(box.v2)
    commit(box.project)

    result = box.pull()

    assert_passed(result)
    assert all((box.claude / name).is_file() for name in box.files)
    assert box.base_sha() == box.v2


def test_tracked_project_message_when_version_missing_and_list_truncated(tmp_path):
    """納入版控而缺 VERSION 與超過 50 檔：清單截斷、訊息逐字、基準點不推進。"""
    extra = {f"rules/n{i:02d}.md": "n\n" for i in range(50)}
    box = Sandbox(tmp_path, extra=extra)
    write(box.claude, {"hooks/a.py": FRAMEWORK["hooks/a.py"]})
    box.set_base(box.v1)
    commit(box.project)

    result = box.pull()

    assert_failed(result)
    assert box.base_sha() == box.v1
    # hooks/a.py 原本就在；rules/x.md 由三方合併帶入
    names = sorted(set(box.files) - {"hooks/a.py", "rules/x.md"})
    backup = next(tmp_path.glob("claude-backup-*"))
    listed = "".join(f"  + {name}\n" for name in names[:50])
    assert failure_block(result.stdout) == (
        f"拉取失敗：框架缺 {len(names)} 個檔，未推進基準點（sync-base.json 未更動）。\n"
        f"{listed}"
        f"  …另有 {len(names) - 50} 個\n"
        "處置：這台機器沒有裝好框架。在暫存目錄執行 git clone "
        "https://github.com/tarrragon/claude.git，再 git checkout "
        f"{box.v2}，把上列檔案複製進 .claude/，然後重跑本命令。\n"
        f"備份位置: {backup}"
    )


# ---- 函式層與組合輸入 ----


def test_use_git_history_switch_on_project_below_repo_root(tmp_path):
    """同一輸入下開關刪除紀錄結果不同；專案在 repo 子目錄時路徑仍對得上。"""
    repo = tmp_path / "mono"
    claude = repo / "sub" / ".claude"
    git(tmp_path, "init", "-q", str(repo))
    write(claude, {"VERSION": "1\n", "hooks/b.py": "B\n"})
    commit(repo)
    git(repo, "rm", "-q", "sub/.claude/hooks/b.py")
    commit(repo)
    config = {"mode": "all", "include": [], "private": []}

    assert find_unexplained_missing(claude, ["hooks/b.py"], config) == ([], False)
    assert find_unexplained_missing(
        claude, ["hooks/b.py"], config, use_git_history=False
    ) == (["hooks/b.py"], False)


def test_conflict_and_missing_keeps_base_and_records_pending(tmp_path):
    box = Sandbox(tmp_path)
    box.install(omit=("hooks/b.py",))
    write(box.claude, {"rules/x.md": "local\n"})
    commit(box.project)

    result = box.pull()

    assert_failed(result)
    assert "  + hooks/b.py" in result.stdout
    assert box.base_sha() == box.v1
    state = json.loads((box.claude / ".sync-state.json").read_text(encoding="utf-8"))
    assert box.v2 in state.values()

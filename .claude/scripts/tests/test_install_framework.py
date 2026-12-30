"""install-framework.py：取鎖定版本的拉取腳本並以 --install 執行。

腳本單獨複製到暫存目錄後以子行程執行；clone 以 GIT_CONFIG_* 的 url.insteadOf
導到本機假上游，HOME 與 TMPDIR 指向測試目錄，不連網。
PATH 前置假 uv：以目前的直譯器執行腳本，避免解析相依套件時連網或寫入家目錄快取。
假上游三版：1.0.0、1.1.0（鎖定版）、1.2.0（最新版），都含真實的拉取腳本與 lib。
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CLAUDE_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = CLAUDE_ROOT / "scripts" / "install-framework.py"
PULL_SCRIPT = CLAUDE_ROOT / "scripts" / "sync-claude-pull.py"
sys.path.insert(0, str(CLAUDE_ROOT))

from lib.sync_pull_install import install_command  # noqa: E402
from lib.sync_pull_merge import REPO_URL  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="假 uv 依賴 shebang")

HOOK_V1 = "A = 1\n\n\n\n\nTAIL = 1\n"
IGNORE_ALL = "*\n!.gitignore\n!sync-base.json\n"
FAKE_UV = f"""#!{sys.executable}
import subprocess, sys
assert sys.argv[1:4] == ["run", "--quiet", "--script"], sys.argv
sys.exit(subprocess.run([sys.executable, *sys.argv[4:]]).returncode)
"""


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


def release(repo: Path, version: str, files: dict[str, str]) -> str:
    write(repo, {"VERSION": f"{version}\n", **files})
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", version)
    git(repo, "tag", f"v{version}")
    return git(repo, "rev-parse", "HEAD")


def framework_sources() -> dict[str, str]:
    files = [PULL_SCRIPT, *sorted((CLAUDE_ROOT / "lib").rglob("*.py"))]
    return {
        p.relative_to(CLAUDE_ROOT).as_posix(): p.read_text(encoding="utf-8")
        for p in files
    }


class Box:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.temp_root = tmp_path / "tmpdir"
        self.temp_root.mkdir()
        self.upstream = tmp_path / "upstream"
        self.upstream.mkdir()
        git(self.upstream, "init", "-q")
        self.v1_files = {
            **framework_sources(),
            "VERSION": "1.0.0\n",
            "settings.json": "{}\n",
            "hooks/a.py": HOOK_V1,
            "rules/x.md": "v1\n",
        }
        self.v1 = release(self.upstream, "1.0.0", self.v1_files)
        self.v2 = release(
            self.upstream,
            "1.1.0",
            {"hooks/a.py": HOOK_V1.replace("A = 1", "A = 2"), "rules/x.md": "v2\n"},
        )
        self.v3 = release(self.upstream, "1.2.0", {"rules/x.md": "v3\n"})
        self.project = tmp_path / "project"
        write(self.project / ".claude", {".gitignore": IGNORE_ALL})
        git(self.project, "init", "-q")
        self.launcher = tmp_path / "alone" / "install-framework.py"
        self.launcher.parent.mkdir()
        shutil.copy(SCRIPT, self.launcher)
        fake_uv = tmp_path / "bin" / "uv"
        write(tmp_path, {"bin/uv": FAKE_UV})
        fake_uv.chmod(0o755)

    @property
    def claude(self) -> Path:
        return self.project / ".claude"

    def commit_project(self, sync_base: str | None) -> None:
        if sync_base is not None:
            write(self.claude, {"sync-base.json": sync_base})
        git(self.project, "add", "-A")
        git(self.project, "commit", "-qm", "c", "--allow-empty")

    def lock(self, sha: str) -> None:
        self.commit_project(json.dumps({"last_synced_base_sha": sha}))

    def read(self, rel: str) -> str:
        return (self.claude / rel).read_text(encoding="utf-8")

    def run(self, cwd: Path | None = None, upstream: Path | None = None, **extra: str):
        env = {
            **os.environ,
            "HOME": str(self.tmp / "home"),
            "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "TMPDIR": str(self.temp_root),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{upstream or self.upstream}.insteadOf",
            "GIT_CONFIG_VALUE_0": REPO_URL,
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
            "SKILL_SYNC_REPO": str(self.tmp / "no-skill-repo"),
            **extra,
        }
        return subprocess.run(
            [sys.executable, str(self.launcher)],
            cwd=cwd or self.project,
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
        )

    def snapshot(self, root: Path | None = None) -> dict[str, str]:
        """工作目錄（含 .git）每個檔的內容雜湊。"""
        root = root or self.project
        return {
            p.relative_to(root).as_posix(): hashlib.sha1(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }

    def leftovers(self) -> list[Path]:
        return list(self.temp_root.glob("claude-install-*"))


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def assert_installed(box: Box, result) -> None:
    assert result.returncode == 0, result.stdout + result.stderr
    assert box.read("VERSION") == "1.1.0\n"
    assert box.read("rules/x.md") == "v2\n"
    assert git(box.project, "status", "--porcelain") == ""
    assert box.leftovers() == []


def assert_stopped(box: Box, result, message: str) -> None:
    assert result.returncode == 1, result.stdout + result.stderr
    lines = result.stderr.strip().splitlines()
    assert len(lines) == 1, result.stderr
    assert lines[0].startswith("[install-framework] ")
    assert message in lines[0]
    assert box.leftovers() == []


def test_new_clone_installs_locked_version_from_copied_script(box):
    box.lock(box.v2)

    assert_installed(box, box.run())


def test_run_from_subdirectory_installs_into_project_root(box):
    box.lock(box.v2)
    sub = box.project / "src"
    sub.mkdir()

    assert_installed(box, box.run(cwd=sub))
    assert not (sub / ".claude").exists()


@pytest.mark.parametrize("name, value", [("GIT_INDEX_FILE", "index"), ("GIT_DIR", "")])
def test_inherited_git_location_vars_do_not_touch_project_repo(box, name, value):
    box.lock(box.v2)
    head = git(box.project, "rev-parse", "HEAD")

    result = box.run(**{name: str(box.project / ".git" / value)})

    assert_installed(box, result)
    assert git(box.project, "rev-parse", "HEAD") == head


def test_older_disk_is_upgraded_and_local_change_kept(box):
    write(box.claude, box.v1_files)
    box.lock(box.v2)
    write(box.claude, {"hooks/a.py": HOOK_V1.replace("TAIL = 1", "TAIL = 'mine'")})

    result = box.run()

    assert_installed(box, result)
    assert box.read("hooks/a.py") == "A = 2\n\n\n\n\nTAIL = 'mine'\n"
    assert "hooks/a.py" in result.stdout


def test_unreachable_upstream_stops(box):
    box.lock(box.v2)
    before = box.snapshot()

    result = box.run(upstream=box.tmp / "missing")

    assert_stopped(box, result, "取得框架失敗，未改動任何檔：")
    assert box.snapshot() == before


def test_unknown_commit_stops_without_installing_latest(box):
    box.lock("0" * 40)
    before = box.snapshot()

    result = box.run()

    assert_stopped(box, result, "鎖定的上游 commit 000000000000 取不到")
    assert box.snapshot() == before


@pytest.mark.parametrize("content", [None, "{not json"])
def test_unreadable_sync_base_stops(box, content):
    box.commit_project(content)
    before = box.snapshot()

    result = box.run()

    assert_stopped(box, result, "讀不到 .claude/sync-base.json 的鎖定版本：")
    assert box.snapshot() == before


@pytest.mark.parametrize(
    "content",
    [
        "[]",
        "{}",
        '{"last_synced_base_sha": 1}',
        '{"last_synced_base_sha": "v1.1.0"}',
        json.dumps({"last_synced_base_sha": "a" * 39}),
        json.dumps({"last_synced_base_sha": "a" * 41}),
        json.dumps({"last_synced_base_sha": "A" * 40}),
        json.dumps({"last_synced_base_sha": "a" * 40 + "\n"}),
    ],
)
def test_sync_base_value_not_a_commit_stops(box, content):
    box.commit_project(content)
    before = box.snapshot()

    result = box.run()

    assert_stopped(box, result, "不是 40 碼的 commit")
    assert box.snapshot() == before


@pytest.mark.parametrize("script", [None, "print('old')\n"])
def test_locked_version_without_install_mode_stops(box, script):
    pull = box.upstream / "scripts" / "sync-claude-pull.py"
    if script is None:
        pull.unlink()
    else:
        pull.write_text(script, encoding="utf-8")
    box.lock(release(box.upstream, "0.9.0", {}))
    before = box.snapshot()

    result = box.run()

    assert_stopped(box, result, "沒有安裝模式")
    assert box.snapshot() == before


def test_outside_git_repo_stops(box):
    plain = box.tmp / "plain"
    write(plain, {".claude/sync-base.json": json.dumps({"last_synced_base_sha": box.v2})})
    before = box.snapshot(plain)

    result = box.run(cwd=plain)

    assert_stopped(box, result, "目前目錄不在 git repo 內")
    assert box.snapshot(plain) == before


def test_missing_uv_stops(box):
    box.lock(box.v2)
    before = box.snapshot()
    only_git = box.tmp / "only-git"
    only_git.mkdir()
    (only_git / "git").symlink_to(shutil.which("git"))

    result = box.run(PATH=str(only_git))

    assert_stopped(box, result, "安裝中止：")
    assert box.snapshot() == before


def test_pull_script_exit_code_is_passed_through(box):
    write(box.upstream, {"scripts/sync-claude-pull.py": "# --install\nraise SystemExit(7)\n"})
    box.lock(release(box.upstream, "1.3.0", {}))

    result = box.run()

    assert result.returncode == 7, result.stdout + result.stderr
    assert "[install-framework]" not in result.stderr
    assert box.leftovers() == []


def test_install_command_points_to_existing_file():
    sha = "a" * 40

    matched = re.fullmatch(rf"uv run https://\S+/{sha}/(\S+)", install_command(sha))

    assert matched
    assert CLAUDE_ROOT / matched.group(1) == SCRIPT
    assert SCRIPT.is_file()

"""sync-pull：合併前一次取回舊版內容，git 行程數不隨檔數增加（tarrragon/claude#216）。

fixture：本機 bare 上游加 blob:none 的 partial clone，不連網。
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "sync-claude-pull.py"
_spec = importlib.util.spec_from_file_location("sync_claude_pull_merge_prefetch", _SCRIPT)
assert _spec and _spec.loader
scp = importlib.util.module_from_spec(_spec)
sys.modules["sync_claude_pull_merge_prefetch"] = scp
_spec.loader.exec_module(scp)  # type: ignore[union-attr]

import lib.sync_pull_install as install  # noqa: E402  (sys.path 由上面的腳本載入設定)
import lib.sync_pull_merge as merge  # noqa: E402

BODY = "".join(f"line{i}\n" for i in range(20))
UP, LO, CLASH = (
    BODY.replace("line3\n", "UP3\n"),
    BODY.replace("line15\n", "LO15\n"),
    BODY.replace("line3\n", "LO3\n"),
)
REAL_RUN = subprocess.run


def git(cwd: Path, *args: str) -> str:
    result = REAL_RUN(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, capture_output=True, text=True,
    )
    assert result.returncode == 0, f"{args}: {result.stderr}"
    return result.stdout.strip()


def write(root: Path, files: dict) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())


class Box:
    """上游版本依序提交；clone 停在最後一版。"""

    def __init__(self, root: Path, versions: list[dict], local: dict) -> None:
        work = root / "work"
        work.mkdir(parents=True)
        git(work, "init", "-q")
        git(work, "config", "uploadpack.allowFilter", "true")
        git(work, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.shas = []
        for files in versions:
            for old in work.iterdir():
                if old.name != ".git":
                    REAL_RUN(["rm", "-r", str(old)], check=True)
            write(work, files)
            git(work, "add", "-A")
            git(work, "commit", "-qm", "c")
            self.shas.append(git(work, "rev-parse", "HEAD"))
        self.clone = root / "clone"
        git(root, "clone", "-q", "--filter=blob:none", f"file://{work}", str(self.clone))
        self.project = root / "project"
        self.claude = self.project / ".claude"
        write(self.claude, local)
        git(self.project, "init", "-q")

    def packs(self) -> int:
        return len(list((self.clone / ".git/objects/pack").glob("*.pack")))

    def merge(self, pending: str | None = None):
        result = merge.apply_upstream_delta(
            self.project, self.clone, self.shas[0], pending_base_sha=pending
        )
        return result, self.snapshot()

    def install(self):
        result = install.apply_framework_version(
            self.project, self.clone, self.shas[-1], self.shas[0], set(), None
        )
        return result, self.snapshot()

    def snapshot(self) -> dict[str, bytes]:
        return {
            p.relative_to(self.claude).as_posix(): p.read_bytes()
            for p in sorted(self.claude.rglob("*")) if p.is_file()
        }


def _many(count: int) -> tuple[dict, dict]:
    base = {f"rules/f{i}.md": f"{i}\n{BODY}" for i in range(count)}
    return (
        {**base, "VERSION": "1.0.0\n"},
        {**{rel: f"{text}new\n" for rel, text in base.items()}, "VERSION": "1.1.0\n"},
    )


def _count_git(monkeypatch, action) -> int:
    calls: list = []

    def run(cmd, *args, **kwargs):
        calls.append(cmd)
        return REAL_RUN(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    action()
    monkeypatch.setattr(subprocess, "run", REAL_RUN)
    return sum(cmd[0] == "git" for cmd in calls)


@pytest.mark.parametrize("mode", ["merge", "install"])
def test_git_process_count_is_independent_of_file_count(tmp_path, monkeypatch, mode):
    counts = []
    for number in (5, 25):
        old, new = _many(number)
        box = Box(tmp_path / str(number), [old, new], old)
        counts.append(_count_git(monkeypatch, getattr(box, mode)))
        assert box.snapshot()["rules/f4.md"] == new["rules/f4.md"].encode()
    assert counts[0] == counts[1], counts


def test_pending_base_reads_do_not_grow_with_file_count(tmp_path, monkeypatch):
    """基準點沒有、待確認基準點有、本地已存在的檔：每檔都要讀 pending 版本。"""
    counts = []
    for number in (5, 25):
        old, new = _many(number)
        box = Box(tmp_path / str(number), [{"VERSION": "1.0.0\n"}, old, new], old)
        counts.append(
            _count_git(monkeypatch, lambda box=box: box.merge(pending=box.shas[1]))
        )
        assert box.snapshot()["rules/f4.md"] == new["rules/f4.md"].encode()
    assert counts[0] == counts[1], counts


def test_batch_works_when_git_ignores_no_lazy_fetch(tmp_path, monkeypatch):
    """舊版 git 不認得 GIT_NO_LAZY_FETCH：剝掉它之後仍是一次取回，不逐物件下載。"""
    monkeypatch.delenv("GIT_NO_LAZY_FETCH", raising=False)

    def run(cmd, *args, **kwargs):
        if kwargs.get("env"):
            kwargs["env"] = {k: v for k, v in kwargs["env"].items() if k != "GIT_NO_LAZY_FETCH"}
        return REAL_RUN(cmd, *args, **kwargs)

    added = []
    for number in (5, 25):
        old, new = _many(number)
        box = Box(tmp_path / str(number), [old, new], old)
        before = box.packs()
        monkeypatch.setattr(subprocess, "run", run)
        box.merge()
        monkeypatch.setattr(subprocess, "run", REAL_RUN)
        added.append(box.packs() - before)
    assert added[0] == added[1], added


MIXED_BASE = {
    "mod.md": BODY, "merge.md": BODY, "clash.md": BODY, "del.md": BODY, "del-mine.md": BODY,
    "gone.md": BODY, "bin": b"\0a\n", "crlf.md": BODY, "Name.md": BODY,
}
MIXED_PENDING = {**MIXED_BASE, "round.md": BODY}
MIXED_HEAD = {
    "mod.md": UP, "merge.md": UP, "clash.md": UP, "gone.md": UP, "bin": b"\0b\n",
    "crlf.md": UP, "Name.md": BODY, "new.md": BODY, "both.md": BODY, "round.md": UP,
}
MIXED_LOCAL = {
    "mod.md": BODY, "merge.md": LO, "clash.md": CLASH, "del.md": BODY, "del-mine.md": LO,
    "bin": b"\0a\n", "crlf.md": LO.replace("\n", "\r\n"), "Name.md": BODY,
    "both.md": "mine\n", "round.md": LO,
}


def _mixed(root: Path):
    box = Box(root, [MIXED_BASE, MIXED_PENDING, MIXED_HEAD], MIXED_LOCAL)
    return box.merge(pending=box.shas[1])


def _one_by_one(root: Path, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(merge, "prefetch_upstream_blobs", lambda *_a, **_k: {})
        return _mixed(root)


def test_batch_and_one_by_one_give_same_result(tmp_path, monkeypatch, capsys):
    batch = _mixed(tmp_path / "batch")
    assert "改為逐檔讀取" not in capsys.readouterr().err
    assert batch == _one_by_one(tmp_path / "single", monkeypatch)
    assert batch[1]["round.md"] == UP.replace("line15\n", "LO15\n").encode()
    assert batch[0][1] == ["both.md", "clash.md"]


FETCH_FAILURES = {
    "nonzero": (b"fatal: simulated", 1),
    "non-utf8-stderr": ("fatal: schannel: 撤銷功能無法檢查".encode("big5"), 1),
    "nothing-fetched": (b"", 0),
}


@pytest.mark.parametrize("failure", list(FETCH_FAILURES))
def test_failed_batch_falls_back_with_same_result(tmp_path, monkeypatch, capsys, failure):
    expected = _one_by_one(tmp_path / "single", monkeypatch)
    stderr, code = FETCH_FAILURES[failure]
    script = (
        "import sys; sys.stdin.read(); "
        f"sys.stderr.buffer.write({stderr!r}); sys.exit({code})"
    )

    def run(cmd, *args, **kwargs):
        # 位元組由真的子行程印出，才會經過 subprocess 的解碼
        if "fetch" in cmd and "--stdin" in cmd:
            cmd = [sys.executable, "-c", script]
        return REAL_RUN(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    capsys.readouterr()

    assert _mixed(tmp_path / "batch") == expected
    assert "改為逐檔讀取" in capsys.readouterr().err


def test_absent_paths(tmp_path):
    box = Box(tmp_path, [{"a.md": BODY}, {"a.md": UP}], {"a.md": BODY})
    blobs = merge.prefetch_upstream_blobs(box.clone, box.shas[0], ["a.md", "no.md", "沒有.md"])
    assert blobs == {"a.md": BODY.encode(), "no.md": None}
    assert os.path.isdir(box.clone)

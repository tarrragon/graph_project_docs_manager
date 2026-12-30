"""要更新或刪除的路徑上有本地連結時，pull 在改任何檔之前停下（3.12.0-W1-079.1）。

每個案例建立拋棄式的上游 repo、專案與專案外資料夾，經 pull.main() 執行；只替換
clone、skill 漂移報告、腳本自我升級判定，與結尾的 hook 登記、匯入檢查。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "sync-claude-pull.py"
_spec = importlib.util.spec_from_file_location("sync_claude_pull_linked_target", _SCRIPT)
assert _spec and _spec.loader
pull = importlib.util.module_from_spec(_spec)
sys.modules["sync_claude_pull_linked_target"] = pull
_spec.loader.exec_module(pull)  # type: ignore[union-attr]

import lib.sync_pull_merge as merge  # noqa: E402  (sys.path 由上面的腳本載入設定)

SUCCESS_MSG = "成功拉取"
V1 = {
    "VERSION": "1.0.0\n",
    "rules/a.md": "a v1\n",
    "rules/b.md": "b v1\n",
    "shared/x.md": "x v1\n",
    "shared/y.md": "y v1\n",
}
V2 = {"rules/a.md": "a v2\n", "rules/b.md": "b v2\n", "shared/x.md": "x v2\n"}

HEADER = (
    "拉取已中止：這次要更新或刪除的路徑上有連結，照寫會改到連結指向的檔。\n"
    "未更新 .claude、未寫入基準點、未改動連結指向的檔。\n"
    "\n"
)
FOOTER = "以上命令在專案根目錄執行。每條連結選一種處置，提交 .claude 的變更後重跑拉取。"


PRESERVE_NOTE = (
    "    （縮排與既有項目相同；沒有 preserve: 或寫成 preserve: [] 時，先改成單獨一行 preserve:）\n"
)


def _link_block(rel: str, target: str, broken: bool = False, preserve_exists: bool = False) -> str:
    link = f".claude/{rel}"
    if preserve_exists:
        keep = f"    在 .claude/sync-preserve.yaml 的 preserve: 底下加一行：  - {rel}\n{PRESERVE_NOTE}"
    else:
        keep = (
            "    { [ -f .claude/sync-preserve.yaml ] || printf 'preserve:\\n' > "
            ".claude/sync-preserve.yaml; } && "
            f"printf '  - %s\\n' '{rel}' >> .claude/sync-preserve.yaml\n"
        )
    if broken:
        replace = (
            f"  處置二，連結已斷，沒有內容可以複製。先把目標放回「{target}」再重跑；"
            "或執行下列命令移除連結（移除後，單一檔之後拉取不會帶回；"
            "資料夾在全量 overlay 會帶回，三方合併可能只帶回部分並報缺檔）：\n"
            f'    rm "{link}"\n'
        )
    else:
        replace = (
            "  處置二，改用框架的檔（連結換成目前內容的副本，指向的檔不受影響）：\n"
            f'    test ! -e "{link}.sync-new" && test ! -L "{link}.sync-new" && '
            f'cp -RL "{link}" "{link}.sync-new" && rm "{link}" && mv "{link}.sync-new" "{link}"\n'
            f"    （{link}.sync-new 已存在時命令會停下；先確認內容並移走它再執行。）\n"
        )
    return (
        f"連結: {link}\n指向: {target}\n"
        "  處置一，保留連結，之後拉取都不更新這個路徑：\n"
        f"{keep}{replace}\n"
    )


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _commit(repo: Path) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c", "--allow-empty")
    return _git(repo, "rev-parse", "HEAD")


def _snapshot(root: Path) -> dict[str, str]:
    """root 下每個檔的雜湊與每個目錄；連結記目標、不跟進。"""
    result: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            key = path.relative_to(root).as_posix()
            if path.is_symlink():
                result[key] = f"link:{os.readlink(path)}"
            elif path.is_file():
                result[key] = hashlib.sha256(path.read_bytes()).hexdigest()
            elif path.is_dir():
                result[key] = "dir"
    return result


class Box:
    """假上游（v1、v2）、已安裝 v1 的專案、專案外資料夾。"""

    def __init__(
        self, tmp_path: Path, monkeypatch, mode: str,
        upstream_deletes: str = "", v2: dict[str, str] | None = None,
    ) -> None:
        self.tmp = tmp_path
        self.upstream = tmp_path / "upstream"
        self.upstream.mkdir()
        _git(self.upstream, "init", "-q")
        _write(self.upstream, V1)
        v1 = _commit(self.upstream)
        _write(self.upstream, V2 if v2 is None else v2)
        if upstream_deletes:
            (self.upstream / upstream_deletes).unlink()
        _commit(self.upstream)
        _git(self.upstream, "tag", "v1.1.0")

        self.outside = tmp_path / "outside"
        self.outside.mkdir()
        self.project = tmp_path / "project"
        self.claude = self.project / ".claude"
        _write(self.claude, V1)
        if mode == "threeway":
            _write(self.claude, {"sync-base.json": json.dumps({"last_synced_base_sha": v1})})
        _git(self.project, "init", "-q")
        self._patch(monkeypatch)
        self.monkeypatch = monkeypatch

    def _patch(self, monkeypatch) -> None:
        def _fake_clone(dest: Path) -> None:
            shutil.copytree(self.upstream, dest, dirs_exist_ok=True)

        scratch = self.tmp / "systmp"
        scratch.mkdir()
        # 備份與超期清理都限制在本案例內，不碰系統暫存目錄
        monkeypatch.setattr(tempfile, "tempdir", str(scratch))
        monkeypatch.setattr(pull, "find_project_root", lambda: self.project)
        monkeypatch.setattr(pull, "clone_repo", _fake_clone)
        monkeypatch.setattr(pull, "report_skill_repo_drift", lambda *_a, **_k: "")
        monkeypatch.setattr(pull, "_decide_script_upgrade", lambda *_a, **_k: (False, None))
        monkeypatch.setattr(pull, "auto_register_hooks", lambda *_a, **_k: None)
        monkeypatch.setattr(pull, "rebuild_local_hooks_from_registry", lambda *_a, **_k: None)
        monkeypatch.setattr(pull, "verify_local_settings_no_hooks", lambda *_a, **_k: None)
        monkeypatch.setattr(pull, "verify_hook_imports", lambda *_a, **_k: 0)

    def link_file(self, rel: str = "rules/a.md") -> str:
        """把框架檔換成指向專案外同內容檔的連結，回傳連結目標。"""
        external = self.outside / Path(rel).name
        shutil.move(self.claude / rel, external)
        (self.claude / rel).symlink_to(external)
        return str(external)

    def link_dir(self, rel: str = "shared") -> str:
        external = self.outside / rel
        shutil.move(self.claude / rel, external)
        (self.claude / rel).symlink_to(external, target_is_directory=True)
        return str(external)

    def link_dangling(self, rel: str = "rules/a.md") -> str:
        missing = self.outside / "missing.md"
        (self.claude / rel).unlink()
        (self.claude / rel).symlink_to(missing)
        return str(missing)

    def pull(self, capsys, *argv: str) -> tuple[int, str]:
        self.monkeypatch.setattr(
            sys, "argv", ["sync-claude-pull.py", "--confirm-overlay", *argv]
        )
        rc = 0
        try:
            pull.main()
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 1
        out = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
        return rc, out


LINKS = {
    "file": (Box.link_file, "rules/a.md"),
    "dir": (Box.link_dir, "shared"),
    "dangling": (Box.link_dangling, "rules/a.md"),
}
MODES = ["overlay", "threeway"]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", list(LINKS))
def test_link_in_write_scope_stops_before_any_write(tmp_path, monkeypatch, capsys, mode, kind):
    box = Box(tmp_path, monkeypatch, mode)
    make, rel = LINKS[kind]
    target = make(box)
    _commit(box.project)
    before = (_snapshot(box.claude), _snapshot(box.outside))

    rc, out = box.pull(capsys)

    assert rc == 1, out
    assert (_snapshot(box.claude), _snapshot(box.outside)) == before
    assert SUCCESS_MSG not in out
    expected = HEADER + _link_block(rel, target, broken=kind == "dangling") + FOOTER
    assert out.rstrip("\n").endswith(expected), out


def test_bump_does_not_write_pin_when_link_found(tmp_path, monkeypatch, capsys):
    box = Box(tmp_path, monkeypatch, "threeway")
    box.link_file()
    _commit(box.project)
    before = (box.claude / "sync-base.json").read_bytes()

    rc, out = box.pull(capsys, "--bump", "v1.1.0")

    assert rc == 1, out
    assert (box.claude / "sync-base.json").read_bytes() == before


def test_upstream_deletion_does_not_reach_outside_file(tmp_path, monkeypatch, capsys):
    # 同資料夾沒有其他變更：停下只能來自刪除
    box = Box(
        tmp_path, monkeypatch, "threeway",
        upstream_deletes="shared/y.md", v2={"rules/b.md": V2["rules/b.md"]},
    )
    box.link_dir()
    _commit(box.project)

    rc, out = box.pull(capsys)

    assert (box.outside / "shared" / "y.md").read_text("utf-8") == V1["shared/y.md"], out
    assert rc == 1, out


def test_message_when_preserve_file_exists(tmp_path, monkeypatch, capsys):
    box = Box(tmp_path, monkeypatch, "threeway")
    target = box.link_file()
    _write(box.claude, {"sync-preserve.yaml": "preserve:\n  - rules/b.md\n"})
    _commit(box.project)

    rc, out = box.pull(capsys)

    assert rc == 1, out
    expected = HEADER + _link_block("rules/a.md", target, preserve_exists=True) + FOOTER
    assert out.rstrip("\n").endswith(expected), out


def test_two_links_repeat_only_the_link_part(tmp_path, monkeypatch, capsys):
    box = Box(tmp_path, monkeypatch, "threeway")
    dir_target = box.link_dir()
    file_target = box.link_file()
    _commit(box.project)

    rc, out = box.pull(capsys)

    assert rc == 1, out
    expected = (
        HEADER
        + _link_block("rules/a.md", file_target)
        + _link_block("shared", dir_target)
        + FOOTER
    )
    assert out.rstrip("\n").endswith(expected), out
    assert out.count("拉取已中止") == 1
    assert out.count(FOOTER) == 1


def _printed_command(out: str, heading: str) -> str:
    lines = out.splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith(f"  {heading}"))
    return lines[index + 1].strip()


@pytest.mark.parametrize("remedy", ["處置一", "處置二"])
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ["file", "dir"])
def test_printed_remedy_then_pull_succeeds(tmp_path, monkeypatch, capsys, kind, mode, remedy):
    box = Box(tmp_path, monkeypatch, mode)
    make, _rel = LINKS[kind]
    make(box)
    _commit(box.project)
    outside_before = _snapshot(box.outside)
    rc, out = box.pull(capsys)
    assert rc == 1, out

    subprocess.run(_printed_command(out, remedy), shell=True, cwd=box.project, check=True)
    _commit(box.project)
    rc, out = box.pull(capsys)

    assert rc == 0, out
    assert SUCCESS_MSG in out
    assert _snapshot(box.outside) == outside_before
    assert (box.claude / "rules/b.md").read_text("utf-8") == V2["rules/b.md"]
    if remedy == "處置二":
        changed = "rules/a.md" if kind == "file" else "shared/x.md"
        assert (box.claude / changed).read_text("utf-8") == V2[changed]


# ---- 對照：不阻擋 ----


def _assert_updated(box: Box, rc: int, out: str) -> None:
    assert rc == 0, out
    assert SUCCESS_MSG in out
    for rel, content in V2.items():
        assert (box.claude / rel).read_text("utf-8") == content


@pytest.mark.parametrize("mode", MODES)
def test_links_outside_write_scope_do_not_block(tmp_path, monkeypatch, capsys, mode):
    box = Box(tmp_path, monkeypatch, mode)
    mine = box.outside / "mine"
    _write(mine, {"note.md": "mine\n"})
    (box.claude / "mine").symlink_to(mine, target_is_directory=True)
    (box.claude / "rules" / "broken.md").symlink_to(box.outside / "nowhere.md")
    _commit(box.project)
    outside_before = _snapshot(box.outside)

    rc, out = box.pull(capsys)

    _assert_updated(box, rc, out)
    assert _snapshot(box.outside) == outside_before


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("claude_is_link", [False, True])
def test_project_without_inner_links_pulls_as_before(
    tmp_path, monkeypatch, capsys, mode, claude_is_link
):
    box = Box(tmp_path, monkeypatch, mode)
    if claude_is_link:
        real = tmp_path / "real-claude"
        shutil.move(box.claude, real)
        box.claude.symlink_to(real, target_is_directory=True)
    _commit(box.project)

    rc, out = box.pull(capsys)

    _assert_updated(box, rc, out)


# ---- 訊息：error-patterns ----


def test_message_for_error_patterns_link(tmp_path, monkeypatch, capsys):
    rel = "error-patterns/process-compliance/PC-001-x.md"
    box = Box(tmp_path, monkeypatch, "overlay", v2={rel: "v2\n"})
    external = box.outside / "PC-001-x.md"
    external.write_text("v1\n", encoding="utf-8")
    (box.claude / rel).parent.mkdir(parents=True)
    (box.claude / rel).symlink_to(external)
    _commit(box.project)

    rc, out = box.pull(capsys)

    assert rc == 1, out
    expected = HEADER + _link_block(rel, str(external)) + FOOTER
    assert out.rstrip("\n").endswith(expected), out


# ---- 處置命令 ----


@pytest.mark.parametrize("order", ["forward", "reverse"])
def test_keep_commands_in_any_order_preserve_both(tmp_path, monkeypatch, capsys, order):
    box = Box(tmp_path, monkeypatch, "threeway")
    box.link_dir()
    box.link_file()
    _commit(box.project)
    rc, out = box.pull(capsys)
    assert rc == 1, out
    lines = out.splitlines()
    commands = [
        lines[i + 1].strip() for i, line in enumerate(lines) if line.startswith("  處置一")
    ]
    assert len(commands) == 2

    for command in commands if order == "forward" else commands[::-1]:
        subprocess.run(command, shell=True, cwd=box.project, check=True)
    _commit(box.project)

    assert pull.load_preserve_list(box.claude) == {"rules/a.md", "shared"}
    rc, out = box.pull(capsys)
    assert rc == 0, out


def test_keep_command_writes_path_with_percent_and_space_verbatim(tmp_path):
    claude = tmp_path / ".claude"
    claude.mkdir()
    rel = "rules/100% done %s.md"
    out = pull.format_linked_targets(claude, {rel: "/elsewhere"})

    subprocess.run(_printed_command(out, "處置一"), shell=True, cwd=tmp_path, check=True)

    assert pull.load_preserve_list(claude) == {rel}


@pytest.mark.parametrize("leftover_is_dir", [False, True])
@pytest.mark.parametrize("kind", ["file", "dir"])
def test_replace_command_stops_on_leftover(
    tmp_path, monkeypatch, capsys, kind, leftover_is_dir
):
    box = Box(tmp_path, monkeypatch, "threeway")
    make, rel = LINKS[kind]
    make(box)
    _commit(box.project)
    rc, out = box.pull(capsys)
    assert rc == 1, out
    leftover = box.claude / f"{rel}.sync-new"
    if leftover_is_dir:
        leftover.mkdir()
    else:
        leftover.write_text("leftover\n", encoding="utf-8")
    before = (_snapshot(box.claude), _snapshot(box.outside))

    done = subprocess.run(_printed_command(out, "處置二"), shell=True, cwd=box.project)

    assert done.returncode != 0
    assert (_snapshot(box.claude), _snapshot(box.outside)) == before


def _break_link(box: Box, kind: str) -> str:
    """把框架檔或資料夾換成斷掉的連結，回傳相對路徑。"""
    if kind == "file":
        box.link_dangling()
        return "rules/a.md"
    shutil.rmtree(box.claude / "shared")
    (box.claude / "shared").symlink_to(box.outside / "gone", target_is_directory=True)
    return "shared"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ["file", "dir"])
def test_broken_link_keep_command_then_pull_succeeds(tmp_path, monkeypatch, capsys, kind, mode):
    box = Box(tmp_path, monkeypatch, mode)
    rel = _break_link(box, kind)
    _commit(box.project)
    rc, out = box.pull(capsys)
    assert rc == 1, out

    subprocess.run(_printed_command(out, "處置一"), shell=True, cwd=box.project, check=True)
    _commit(box.project)
    rc, out = box.pull(capsys)

    assert rc == 0, out
    assert (box.claude / rel).is_symlink()
    assert not (box.outside / "gone").exists()
    assert (box.claude / "rules/b.md").read_text("utf-8") == V2["rules/b.md"]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ["file", "dir"])
def test_broken_link_remove_command_then_pull(tmp_path, monkeypatch, capsys, kind, mode):
    """移除斷掉的連結後，哪些內容會帶回（訊息括號內的說法以本案例為準）。"""
    box = Box(tmp_path, monkeypatch, mode)
    rel = _break_link(box, kind)
    _commit(box.project)
    rc, out = box.pull(capsys)
    assert rc == 1, out

    subprocess.run(_printed_command(out, "處置二"), shell=True, cwd=box.project, check=True)
    _commit(box.project)
    rc, out = box.pull(capsys)

    if kind == "file":
        assert rc == 0, out
        assert not (box.claude / rel).exists()
    elif mode == "overlay":
        assert rc == 0, out
        assert sorted(p.name for p in (box.claude / rel).iterdir()) == ["x.md", "y.md"]
    else:
        assert rc == 1, out
        assert "框架缺" in out
        assert not (box.claude / rel / "y.md").exists()


# ---- 備份與還原 ----


def test_backup_keeps_live_relative_links_and_skips_only_broken(tmp_path, monkeypatch, capsys):
    claude = tmp_path / ".claude"
    _write(claude, {"real.md": "r\n", "d/in.md": "i\n"})
    (claude / "rel.md").symlink_to("real.md")
    (claude / "reldir").symlink_to("d", target_is_directory=True)
    (claude / "broken.md").symlink_to("missing.md")
    (claude / "__pycache__").symlink_to("missing-cache")
    cwd = tmp_path / "cwd"
    _write(cwd, {"missing.md": "same name in cwd\n"})
    monkeypatch.chdir(cwd)
    dest = tmp_path / "backup"

    pull.backup_claude_dir(claude, dest)

    assert (dest / "rel.md").read_text("utf-8") == "r\n"
    assert (dest / "reldir" / "in.md").read_text("utf-8") == "i\n"
    assert not os.path.lexists(dest / "broken.md")
    out = capsys.readouterr().out
    assert "broken.md -> missing.md" in out
    assert "沒有備份" in out
    assert "missing-cache" not in out


def _broken_outside_scope(box: Box) -> Path:
    link = box.claude / "rules" / "broken.md"
    link.symlink_to("nowhere.md")
    _commit(box.project)
    return link


@pytest.mark.parametrize("mode", MODES)
def test_printed_restore_command_keeps_broken_link(tmp_path, monkeypatch, capsys, mode):
    box = Box(tmp_path, monkeypatch, mode)
    link = _broken_outside_scope(box)
    rc, out = box.pull(capsys)
    assert rc == 0, out
    command = next(
        line.split("執行: ", 1)[1] for line in out.splitlines() if "如需還原" in line
    )

    subprocess.run(command, shell=True, cwd=box.project, check=True)

    assert os.readlink(link) == "nowhere.md"
    assert (box.claude / "rules/b.md").read_text("utf-8") == V1["rules/b.md"]


def test_threeway_rollback_keeps_broken_link(tmp_path, monkeypatch, capsys):
    box = Box(tmp_path, monkeypatch, "threeway")
    link = _broken_outside_scope(box)
    before = _snapshot(box.claude)
    original = merge._read_upstream_blob
    failed_on: list[str] = []

    def _fail_on_second_file(temp_dir, sha, rel_path, *args, **kwargs):
        if rel_path == "rules/b.md":
            failed_on.append(rel_path)
            raise merge.BaseBlobReadError(sha, rel_path, b"read failed")
        return original(temp_dir, sha, rel_path, *args, **kwargs)

    monkeypatch.setattr(merge, "_read_upstream_blob", _fail_on_second_file)

    rc, out = box.pull(capsys)

    assert rc == 1, out
    assert failed_on == ["rules/b.md"]
    assert "回滾中" in out
    assert _snapshot(box.claude) == before
    assert os.readlink(link) == "nowhere.md"


# ---- 函式層 ----


def test_unreadable_link_is_reported_as_link(tmp_path, monkeypatch, capsys):
    claude = tmp_path / ".claude"
    _write(claude, {"rules/real.md": "r\n"})
    (claude / "rules" / "a.md").symlink_to(claude / "rules" / "real.md")

    def _deny(_path):
        raise PermissionError("denied")

    monkeypatch.setattr(os, "readlink", _deny)

    links = pull.find_linked_targets(claude, ["rules/a.md"], set(), None)

    assert links == {"rules/a.md": "（讀取失敗）"}
    assert "無法判斷是否為連結" in capsys.readouterr().err


def test_paths_never_written_are_skipped(tmp_path):
    claude = tmp_path / ".claude"
    outside = tmp_path / "outside"
    outside.mkdir()
    rels = [
        "rules/written.md",
        "rules/preserved.md",
        "settings.local.json",
        "skills/overridden/SKILL.md",
        "skills/unselected/SKILL.md",
    ]
    for rel in rels:
        path = claude / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(outside / path.name)
    _write(claude, {"skills/overridden/.skill-sync-override": ""})
    config = {"mode": "select", "include": ["overridden"], "private": []}

    links = pull.find_linked_targets(claude, rels, {"rules/preserved.md"}, config)

    assert list(links) == ["rules/written.md"]


# ---- 不在上游清單內的寫入點 ----

PC_DIR = "error-patterns/process-compliance"
THEIRS = f"{PC_DIR}/PC-900-theirs.md"
MINE = f"{PC_DIR}/PC-900-mine.md"


def _pc_box(tmp_path, monkeypatch, mode: str, v2: dict[str, str]) -> Box:
    box = Box(tmp_path, monkeypatch, mode, v2=v2)
    _write(box.claude, {MINE: "mine\n"})
    return box


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("rel", [THEIRS, "error-patterns/newcat/sub/PC-950-n.md"])
def test_preserved_link_dir_gets_no_new_file_or_directory(tmp_path, monkeypatch, capsys, mode, rel):
    """撞號重編與新子資料夾都不可寫進已列 sync-preserve 的連結資料夾。"""
    box = _pc_box(tmp_path, monkeypatch, mode, {rel: "---\nid: PC-900\n---\n\nt\n"})
    box.link_dir("error-patterns")
    _write(box.claude, {"sync-preserve.yaml": "preserve:\n  - error-patterns\n"})
    _commit(box.project)
    before = _snapshot(box.outside)

    rc, out = box.pull(capsys)

    assert rc == 0, out
    assert _snapshot(box.outside) == before


def test_collision_still_renumbered_without_preserve(tmp_path, monkeypatch, capsys):
    box = _pc_box(tmp_path, monkeypatch, "threeway", {THEIRS: "---\nid: PC-900\n---\n\nt\n"})
    _commit(box.project)

    rc, out = box.pull(capsys)

    assert rc == 0, out
    assert (box.claude / PC_DIR / "PC-901-theirs.md").is_file()


@pytest.mark.parametrize("nested", [False, True])
def test_legacy_github_link_is_left_alone(tmp_path, monkeypatch, capsys, nested):
    box = Box(tmp_path, monkeypatch, "threeway", v2={**V2, ".github/w/ci.yml": "ci\n"})
    _write(box.outside, {"gh/w/ci.yml": "ci\n"})
    (box.outside / "empty").mkdir()
    links = {".github": "gh"}
    if nested:
        (box.claude / ".github").mkdir()
        links = {".github/w": "gh/w", ".github/e": "empty"}
    for rel, target in links.items():
        (box.claude / rel).symlink_to(box.outside / target, target_is_directory=True)
    _write(box.project, {".git/info/exclude": ".claude/.github\n"})
    _commit(box.project)
    before = _snapshot(box.outside)

    rc, out = box.pull(capsys)

    assert rc == 0, out
    assert _snapshot(box.outside) == before
    assert all((box.claude / rel).is_symlink() for rel in links)


def test_flutter_md_link_is_not_written_through(tmp_path, monkeypatch, capsys):
    box = Box(
        tmp_path, monkeypatch, "threeway", v2={**V2, "project-templates/FLUTTER.md": "theirs\n"}
    )
    _write(box.outside, {"F.md": "mine\n"})
    (box.project / "FLUTTER.md").symlink_to(box.outside / "F.md")
    _commit(box.project)

    rc, out = box.pull(capsys)

    assert rc == 0, out
    assert (box.outside / "F.md").read_text("utf-8") == "mine\n"
    assert "FLUTTER.md 是連結，未更新" in out


def test_version_address_behind_link_is_reported_not_written(tmp_path):
    claude = tmp_path / ".claude"
    plugin = tmp_path / "outside"
    _write(claude, {"skills/demo/SKILL.md": "---\nname: demo\nmetadata:\n  version: 1.9.0\n---\n"})
    _write(plugin, {"plugin.json": '{"version": "1.7.0"}\n'})
    (claude / "skills/demo/.claude-plugin").symlink_to(plugin, target_is_directory=True)

    unresolved = merge._align_skill_version_addresses(claude, {"demo"}, [])

    assert (plugin / "plugin.json").read_text("utf-8") == '{"version": "1.7.0"}\n'
    assert any("位於連結 .claude/skills/demo/.claude-plugin" in line for line in unresolved)


# ---- Windows junction（以替換模擬，沒有在 Windows 實機驗證） ----


def _fake_junction(monkeypatch, junction: Path, has_is_junction: bool) -> None:
    if has_is_junction:
        monkeypatch.setattr(Path, "is_junction", lambda self: self == junction, raising=False)
    else:  # Python 3.11
        # 3.13 的 Path 基底類別也定義 is_junction，只刪 Path 上的不會走到後備
        for cls in Path.__mro__:
            if "is_junction" in vars(cls):
                monkeypatch.delattr(cls, "is_junction")
        monkeypatch.setattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003, raising=False)
        real = os.lstat
        monkeypatch.setattr(
            os, "lstat",
            lambda path, **kw: SimpleNamespace(st_reparse_tag=0xA0000003)
            if Path(path) == junction else real(path, **kw),
        )
    real_readlink = os.readlink
    monkeypatch.setattr(
        os, "readlink",
        lambda path, **kw: "C:\\elsewhere" if Path(path) == junction else real_readlink(path, **kw),
    )


@pytest.mark.parametrize("has_is_junction", [True, False])
def test_junction_is_treated_as_link(tmp_path, monkeypatch, has_is_junction):
    claude = tmp_path / ".claude"
    _write(claude, {"jdir/mine.sh": "#!/bin/sh\n", "stale.md": "s\n"})
    (claude / "jdir/mine.sh").chmod(0o644)
    _fake_junction(monkeypatch, claude / "jdir", has_is_junction)

    assert pull.find_linked_targets(claude, ["jdir/x.md"], set(), None) == {"jdir": "C:\\elsewhere"}
    assert pull.restore_executable_bits(claude) == 0
    assert pull.preview_overlay_changes(tmp_path / "up", claude, set())[1] == [("stale.md", False)]
    assert pull.cleanup_stale_files(claude, set())[0] == ["stale.md"]
    assert (claude / "jdir/mine.sh").is_file()


def test_missing_path_is_not_a_link_without_is_junction(tmp_path, monkeypatch, capsys):
    _fake_junction(monkeypatch, tmp_path / "jdir", has_is_junction=False)

    assert pull.link_target(tmp_path / "missing" / "a.md") is None
    assert capsys.readouterr().err == ""

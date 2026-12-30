"""onboard 列出沒有進版控的專案宣告檔；舊版框架沒有判定模組時不列、不中斷."""

import shutil
import subprocess
from pathlib import Path

import pytest

from project_init.commands.onboard import _collect_gitignore_items, _print_gitignore_section
from project_init.lib.onboard_checker import check_gitignore_completeness

REAL_LIB = Path(__file__).resolve().parents[3] / "lib"
GATE = ".claude/project-integration/merge-gate.yaml"
BASE = ".claude/sync-base.json"
REGISTRY = ".claude/project-integration/hook-registry.yaml"
PRESERVE = ".claude/sync-preserve.yaml"


def write(root: Path, name: str, text: str = "x\n") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".claude" / "lib").mkdir(parents=True)
    shutil.copy(REAL_LIB / "project_declarations.py", tmp_path / ".claude" / "lib")
    return tmp_path


def declaration_items(info):
    return [i for i in _collect_gitignore_items(info) if "宣告檔沒有進版控" in i.description]


def test_ignored_claude_dir_lists_status_and_consequence(project: Path, capsys) -> None:
    write(project, ".gitignore", "/.claude/\n")
    for name in (GATE, REGISTRY, BASE, PRESERVE):
        write(project, name)

    info = check_gitignore_completeness(project)
    _print_gitignore_section(info)
    out = capsys.readouterr().out

    assert [p for p, _, _ in info.unversioned_declarations] == [GATE, REGISTRY, BASE, PRESERVE]
    for path, status, consequence in info.unversioned_declarations:
        assert status == "被忽略"
        assert f"{path}（{status}）：{consequence}" in out
    [item] = declaration_items(info)
    assert item.description == "有 4 個專案宣告檔沒有進版控"
    assert BASE in item.hint and PRESERVE not in item.hint
    assert "移除忽略規則後 git add" in item.hint


def test_listed_without_gitignore_file(project: Path) -> None:
    write(project, GATE)

    info = check_gitignore_completeness(project)

    assert [(p, s) for p, s, _ in info.unversioned_declarations] == [(GATE, "未追蹤")]


def test_tracked_declarations_produce_nothing(project: Path, capsys) -> None:
    write(project, ".gitignore", "coverage/\n")
    write(project, GATE)
    subprocess.run(["git", "-C", str(project), "add", GATE], check=True)

    info = check_gitignore_completeness(project)
    _print_gitignore_section(info)

    assert info.unversioned_declarations == []
    assert declaration_items(info) == []
    assert "沒有進版控" not in capsys.readouterr().out


def test_old_framework_without_module_returns_empty(project: Path) -> None:
    (project / ".claude" / "lib" / "project_declarations.py").unlink()
    write(project, ".gitignore", "coverage/\n")
    write(project, GATE)

    info = check_gitignore_completeness(project)

    assert info.unversioned_declarations == []
    assert declaration_items(info) == []


def test_git_failure_does_not_abort_and_reports_reason(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    (tmp_path / ".claude" / "lib").mkdir(parents=True)
    shutil.copy(REAL_LIB / "project_declarations.py", tmp_path / ".claude" / "lib")
    write(tmp_path, GATE)

    info = check_gitignore_completeness(tmp_path)

    assert info.unversioned_declarations == []
    assert "not a git repository" in capsys.readouterr().err

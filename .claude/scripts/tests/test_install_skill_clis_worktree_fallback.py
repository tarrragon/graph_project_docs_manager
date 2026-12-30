"""CLI shim 在 linked worktree 找不到框架 skill 時改用主 checkout。

框架未納入版控的專案，worktree 內沒有 .claude/，shim 改用主 checkout 的 skill；
主 checkout 也沒有、而專案留有 .claude/sync-base.json 時印出安裝命令。
其餘情形（非 git、沒裝過框架、submodule、bare repo）的訊息與結束碼不變。

以 sh 執行 shim_body() 的輸出，PATH 上放假的 uv 回報 shim 選中的 skill 目錄。
所有寫入都在 tmp_path 下，不呼叫 install()，不動任何 bin 目錄。
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "install-skill-clis.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("install_skill_clis_fallback", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


_MOD = _load_module()
_CLI = "ticket"
_SHA = "0123456789abcdef0123456789abcdef01234567"
_URL = "https://raw.githubusercontent.com/tarrragon/claude/{}/scripts/install-framework.py"
# 模擬真實 uv：--directory 會切換 cwd，--project 不會
_FAKE_UV = """#!/bin/sh
flag=$3
dir=$4
cli=$5
if [ "$flag" = --directory ]; then cd "$dir" || exit 9; fi
printf '%s\\n' "$dir" "$cli" "$SKILL_CLI_CALLER_CWD" "$(pwd -P)" "$flag"
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    # git 回報實體路徑；macOS 的暫存目錄經 symlink，需先 resolve 才能比對
    return tmp_path.resolve()


@pytest.fixture
def env(root: Path) -> dict:
    fake = root / "fakebin" / "uv"
    fake.parent.mkdir()
    fake.write_text(_FAKE_UV, encoding="utf-8")
    fake.chmod(0o755)
    result = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    result["PATH"] = f"{fake.parent}{os.pathsep}{result['PATH']}"
    result["GIT_CONFIG_GLOBAL"] = os.devnull
    result["GIT_CONFIG_NOSYSTEM"] = "1"
    result["GIT_CEILING_DIRECTORIES"] = str(root.parent)
    return result


def _git(env: dict, cwd: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(
        ["git", "-C", str(cwd), *identity, *args],
        check=True, capture_output=True, env=env, timeout=60,
    )


def _add_skill(project: Path, cli: str = _CLI) -> Path:
    skill = project / ".claude" / "skills" / cli
    skill.mkdir(parents=True)
    (skill / "pyproject.toml").write_text("", encoding="utf-8")
    return skill


def _add_sync_base(project: Path, sha: str | None = _SHA) -> None:
    claude = project / ".claude"
    claude.mkdir(exist_ok=True)
    body = f'{{\n  "last_synced_base_sha": "{sha}"\n}}\n' if sha else "{}\n"
    (claude / "sync-base.json").write_text(body, encoding="utf-8")


def _init_repo(env: dict, project: Path, ignore_claude: bool = True) -> Path:
    project.mkdir(parents=True)
    _git(env, project, "init", "-q")
    if ignore_claude:
        (project / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    _git(env, project, "add", "-A")
    _git(env, project, "commit", "-q", "--allow-empty", "-m", "init")
    return project


def _add_worktree(env: dict, project: Path, worktree: Path) -> Path:
    _git(env, project, "worktree", "add", "-q", "--detach", str(worktree))
    return worktree


def _run_shim(env: dict, root: Path, cwd: Path, cli: str = _CLI) -> subprocess.CompletedProcess:
    shim = root / f"shim-{cli}"
    shim.write_text(_MOD.shim_body(cli), encoding="utf-8")
    return subprocess.run(
        ["sh", str(shim), "--help"],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=60,
    )


def _assert_runs(
    result: subprocess.CompletedProcess,
    skill: Path,
    caller: Path,
    cli: str = _CLI,
    borrowed: bool = False,
):
    """borrowed：skill 取自主 checkout，行程 cwd 須留在呼叫者目錄（--project）。"""
    assert result.returncode == 0, result.stderr
    selected, name, caller_env, cwd, flag = result.stdout.splitlines()
    assert (selected, name, caller_env) == (str(skill), cli, str(caller))
    assert cwd == str(caller if borrowed else skill)
    assert flag == ("--project" if borrowed else "--directory")


def _not_found(cli: str = _CLI) -> str:
    return (
        f"{cli}: 找不到當前專案的 .claude/skills/{cli}"
        "（cwd 不在已配置專案內，或非 git 倉庫）\n"
    )


def _not_installed(main: Path, sha: str, cli: str = _CLI) -> str:
    return (
        f"{cli}: 這台機器還沒有安裝框架（{main}/.claude/VERSION 不存在）。"
        f"在 {main} 執行下列命令後重跑：\n"
        f"  uv run {_URL.format(sha)}\n"
    )


def _assert_fails(result: subprocess.CompletedProcess, stderr: str):
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == stderr


@pytest.mark.parametrize("cli", _MOD.CLI_NAMES)
def test_ignored_framework_worktree_uses_main_checkout(env, root, cli):
    main = _init_repo(env, root / "main")
    skill = _add_skill(main, cli)
    worktree = _add_worktree(env, main, root / "wt")

    _assert_runs(_run_shim(env, root, worktree, cli), skill, worktree, cli, borrowed=True)


def test_main_checkout_path_with_space_and_nested_cwd(env, root):
    main = _init_repo(env, root / "my project")
    skill = _add_skill(main)
    worktree = _add_worktree(env, main, root / "my worktree")
    nested = worktree / "a" / "b"
    nested.mkdir(parents=True)

    _assert_runs(_run_shim(env, root, nested), skill, nested, borrowed=True)


def test_tracked_framework_worktree_uses_its_own_skill(env, root):
    main = root / "main"
    _add_skill(main)
    _git(env, main, "init", "-q")
    _git(env, main, "add", "-A")
    _git(env, main, "commit", "-q", "-m", "init")
    worktree = _add_worktree(env, main, root / "wt")

    _assert_runs(
        _run_shim(env, root, worktree), worktree / ".claude" / "skills" / _CLI, worktree
    )


def test_main_checkout_uses_its_own_skill(env, root):
    main = _init_repo(env, root / "main")
    skill = _add_skill(main)

    _assert_runs(_run_shim(env, root, main), skill, main)


@pytest.mark.parametrize("where", ["main", "wt"])
def test_framework_not_installed_prints_install_command(env, root, where):
    main = _init_repo(env, root / "main")
    _add_sync_base(main)
    _add_worktree(env, main, root / "wt")

    _assert_fails(_run_shim(env, root, root / where), _not_installed(main, _SHA))


@pytest.mark.parametrize("sha", [None, "abc123"])
def test_sync_base_without_full_sha_keeps_placeholder(env, root, sha):
    main = _init_repo(env, root / "main")
    _add_sync_base(main, sha)

    _assert_fails(_run_shim(env, root, main), _not_installed(main, "<last_synced_base_sha>"))


def test_install_message_keeps_backslashes_in_path(env, root):
    main = _init_repo(env, root / "back\\name\\cproj")
    _add_sync_base(main)

    _assert_fails(_run_shim(env, root, main), _not_installed(main, _SHA))


def test_duplicate_sync_base_key_takes_first_sha(env, root):
    main = _init_repo(env, root / "main")
    _add_sync_base(main)
    (main / ".claude" / "sync-base.json").write_text(
        f'{{\n  "last_synced_base_sha": "{_SHA}",\n'
        f'  "last_synced_base_sha": "{"f" * 40}"\n}}\n',
        encoding="utf-8",
    )

    _assert_fails(_run_shim(env, root, main), _not_installed(main, _SHA))


@pytest.mark.parametrize("where", ["main", "wt"])
def test_never_installed_project_message_unchanged(env, root, where):
    main = _init_repo(env, root / "main")
    _add_worktree(env, main, root / "wt")

    _assert_fails(_run_shim(env, root, root / where), _not_found())


def test_installed_framework_missing_one_skill_message_unchanged(env, root):
    main = _init_repo(env, root / "main")
    _add_sync_base(main)
    (main / ".claude" / "VERSION").write_text("3.0.0\n", encoding="utf-8")

    _assert_fails(_run_shim(env, root, main), _not_found())


def test_outside_git_repo_message_unchanged(env, root):
    plain = root / "plain"
    _add_skill(plain)
    _add_sync_base(plain)

    _assert_fails(_run_shim(env, root, plain), _not_found())


def test_submodule_does_not_borrow_superproject_skill(env, root):
    source = _init_repo(env, root / "source")
    superproject = _init_repo(env, root / "super")
    _add_skill(superproject)
    _git(env, superproject, "-c", "protocol.file.allow=always",
         "submodule", "add", "-q", str(source), "sub")

    _assert_fails(_run_shim(env, root, superproject / "sub"), _not_found())


def test_submodule_with_own_sync_base_points_to_itself(env, root):
    source = root / "source"
    _add_sync_base(_init_repo(env, source))
    _git(env, source, "add", "-f", ".claude/sync-base.json")
    _git(env, source, "commit", "-q", "-m", "sync base")
    superproject = _init_repo(env, root / "super")
    _add_skill(superproject)
    _add_sync_base(superproject, "f" * 40)
    _git(env, superproject, "-c", "protocol.file.allow=always",
         "submodule", "add", "-q", str(source), "sub")
    submodule = superproject / "sub"

    _assert_fails(_run_shim(env, root, submodule), _not_installed(submodule, _SHA))


def test_bare_repo_worktree_message_unchanged(env, root):
    source = _init_repo(env, root / "source")
    _git(env, root, "clone", "-q", "--bare", str(source), str(root / "bare.git"))
    # bare.git 的上層目錄放框架：不得被當成主 checkout
    _add_skill(root)
    worktree = _add_worktree(env, root / "bare.git", root / "bare-wt")

    _assert_fails(_run_shim(env, root, worktree), _not_found())

"""複本標籤（lib.ticket_id_tag）的產生與讀寫測試，以暫存 repo 實跑 git。"""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from lib import ticket_id_tag as T  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture(autouse=True)
def isolated_git_env(tmp_path, monkeypatch):
    """隔離使用者的全域設定與繼承的 repo 定位變數。"""
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global.gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


@pytest.fixture
def repo(tmp_path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    return path


def test_valid_tags_set():
    tags = T.valid_tags()
    assert len(tags) == len(set(tags)) == 11340
    assert not {"W10", "KW3", "WW3"} & set(tags)


def test_missing_key_reads_none(repo):
    assert T.read_tag(repo) is None


def test_create_writes_local_config(repo):
    tag = T.get_or_create_tag(repo)
    assert tag in T.valid_tags()
    assert _git(repo, "config", "--local", "--get", T.CONFIG_KEY).strip() == tag
    assert T.get_or_create_tag(repo) == tag


def test_preset_value_is_kept(repo):
    _git(repo, "config", "--local", T.CONFIG_KEY, "K7M")
    assert T.get_or_create_tag(repo) == "K7M"


def test_linked_worktree_shares_tag(repo, tmp_path):
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit",
         "-q", "--allow-empty", "-m", "init")
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", str(linked))
    tag = T.get_or_create_tag(linked)
    assert T.read_tag(repo) == tag
    assert T.get_or_create_tag(repo) == tag


def test_global_only_key_is_ignored(repo):
    _git(repo, "config", "--global", T.CONFIG_KEY, "K7M")
    assert T.read_tag(repo) is None
    T.get_or_create_tag(repo)
    assert _git(repo, "config", "--local", "--get", T.CONFIG_KEY).strip()


@pytest.mark.parametrize("names", [
    ("GIT_DIR",), ("GIT_COMMON_DIR",), ("GIT_DIR", "GIT_WORK_TREE"), ("GIT_CONFIG",),
])
def test_inherited_repo_location_vars_are_ignored(repo, tmp_path, monkeypatch, names):
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    _git(other, "config", "--local", T.CONFIG_KEY, "P2X")
    values = {
        "GIT_DIR": other / ".git", "GIT_COMMON_DIR": other / ".git",
        "GIT_WORK_TREE": other, "GIT_CONFIG": other / ".git" / "config",
    }
    with monkeypatch.context() as env:
        for name in names:
            env.setenv(name, str(values[name]))
        assert T.read_tag(repo) is None
        tag = T.get_or_create_tag(repo)
    assert _git(repo, "config", "--local", "--get", T.CONFIG_KEY).strip() == tag
    assert _git(other, "config", "--local", "--get", T.CONFIG_KEY).strip() == "P2X"


def test_safe_directory_from_environment_is_kept(repo, monkeypatch):
    """以環境變數傳入的 git 設定不可一併清掉，否則擁有者不同的 repo 會讀不到。"""
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "safe.directory")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "*")
    assert T.read_tag(repo) is None


def test_env_without_repo_location_removes_only_location_vars(monkeypatch):
    removed = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CONFIG"}
    kept = {"GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_SSL_CAINFO"}
    for name in removed | kept:
        monkeypatch.setenv(name, "x")
    env = T.env_without_repo_location()
    assert not removed & set(env)
    assert kept <= set(env)
    assert T.os.environ["GIT_DIR"] == "x"  # 回傳複本，不動目前行程的環境


def test_non_git_directory_raises(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(T.TicketTagError, match="git init"):
        T.get_or_create_tag(plain)
    assert list(plain.iterdir()) == []


@pytest.mark.parametrize("value", ["W10", "KW3", "ABC", "123", "k7m", "K7MM", ""])
def test_invalid_value_raises_and_is_kept(repo, value):
    _git(repo, "config", "--local", T.CONFIG_KEY, value)
    with pytest.raises(T.TicketTagError, match="--unset-all"):
        T.get_or_create_tag(repo)
    assert _git(repo, "config", "--local", "--get", T.CONFIG_KEY) == value + "\n"


def test_unwritable_config_raises(repo):
    # 以既存的 lock 檔讓寫入失敗；權限位對 root 無效
    (repo / ".git" / "config.lock").touch()
    with pytest.raises(T.TicketTagError, match="無法寫入.*could not lock"):
        T.get_or_create_tag(repo)
    assert T.read_tag(repo) is None

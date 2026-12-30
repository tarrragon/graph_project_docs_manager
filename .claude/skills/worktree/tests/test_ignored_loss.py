"""
ignored_loss.removal_findings：移除 worktree 前判定會遺失的被忽略檔

以 tmp_path 建真實 git repo 與 linked worktree，不 mock git 與檔案系統。
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import ignored_loss  # noqa: E402
from ignored_loss import IgnoredFilesUnavailable, LossFinding, removal_findings  # noqa: E402

IGNORE_RULES = (
    ".env\n.env.*\n*.pem\n*.keystore\n*.pyc\nscratch/\nnode_modules/\npublic/\nconf/\nout/\n"
    "credentials.json\nsettings.local.json\nkey.properties\nsecrets/\n.claude/plans/\n"
    ".claude/analyses/\n.claude/handoff/\n"
)


def _git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)


@pytest.fixture
def trees(tmp_path):
    main, wt = tmp_path / "main", tmp_path / "wt"
    main.mkdir()
    _git(main, "init", "-b", "main")
    (main / ".gitignore").write_text(IGNORE_RULES)
    _git(main, "add", ".")
    _git(main, "commit", "-m", "init")
    _git(main, "worktree", "add", "-b", "x", str(wt))
    return main, wt


def _write(root, rel, content="v"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def _findings(trees, **kwargs):
    main, wt = trees
    return removal_findings(str(wt), str(main), **kwargs)


def _blocked(findings):
    return [name for item in findings.blockers for name in item.files]


@pytest.mark.parametrize("rel", [
    ".env", "conf/a/.env.x", "a.pem", "app.keystore", "credentials.json",
    "settings.local.json", "key.properties", "secrets/token", ".claude/plans/p.md",
    ".claude/analyses/a.md", ".claude/handoff/h.json",
])
def test_irreplaceable_file_blocks(trees, rel):
    _write(trees[1], rel)
    assert _blocked(_findings(trees)) == [rel]


@pytest.mark.parametrize("rel", ["node_modules/p/.env", "public/tags/.env", "out/a.txt", "a.pyc"])
def test_regenerable_or_unlisted_file_does_not_block(trees, rel):
    _write(trees[1], rel)
    findings = _findings(trees)
    assert findings.blockers == [] and findings.disposable == []


def test_no_ignored_file_is_empty(trees):
    findings = _findings(trees)
    assert findings.blockers == [] and findings.disposable == []


def test_same_content_as_main_does_not_block(trees):
    _write(trees[0], ".env", "same")
    _write(trees[1], ".env", "same")
    assert _findings(trees).blockers == []


def test_different_content_from_main_blocks(trees):
    _write(trees[0], ".env", "aaaa")
    _write(trees[1], ".env", "bbbb")
    assert _blocked(_findings(trees)) == [".env"]


def test_symlink_does_not_block(trees):
    target = _write(trees[0], "real.txt")
    (trees[1] / ".env").symlink_to(target)
    assert _findings(trees).blockers == []


def test_scratch_is_disposable_including_env_and_cjk_names(trees):
    for rel in ("scratch/n/排查.md", "scratch/.env"):
        _write(trees[1], rel)
    findings = _findings(trees)
    assert findings.disposable == ["scratch/.env", "scratch/n/排查.md"]
    assert findings.blockers == []


@pytest.mark.parametrize("rule, rel, field", [
    (".claude/plans/", ".claude/plans/p.md", "blocked"),
    ("scratch/sub/", "scratch/sub/n.txt", "disposable"),
])
def test_file_under_listed_parent_and_child_dir_appears_once(trees, rule, rel, field):
    """父目錄沒有 tracked 檔、規則只列子目錄：git 同時回報父與子兩個目錄項。"""
    (trees[1] / ".gitignore").write_text(rule + "\n")
    _write(trees[1], rel)
    findings = _findings(trees)
    names = _blocked(findings) if field == "blocked" else findings.disposable
    assert names == [rel]


def test_empty_scratch_dir_is_not_listed(trees):
    (trees[1] / "scratch").mkdir()
    assert _findings(trees).disposable == []


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root 不受權限限制")
def test_unreadable_directory_raises(trees):
    folder = _write(trees[1], "conf/a/.env.x").parent
    folder.chmod(0)
    try:
        with pytest.raises(IgnoredFilesUnavailable):
            _findings(trees)
    finally:
        folder.chmod(0o755)


def test_git_failure_raises(trees, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(IgnoredFilesUnavailable):
        removal_findings(str(plain), str(trees[0]))


def test_timeout_raises(trees):
    with pytest.raises(IgnoredFilesUnavailable, match="逾時"):
        _findings(trees, timeout=0)


def test_same_main_and_worktree_raises(trees):
    _write(trees[1], ".env")
    with pytest.raises(IgnoredFilesUnavailable, match="找不到主 checkout"):
        removal_findings(str(trees[1]), str(trees[1]))


def test_registered_checks_are_reported_in_order(trees, monkeypatch):
    _write(trees[1], ".env")
    fake = LossFinding("個框架檔有本地修改", ["x.py"])
    monkeypatch.setattr(ignored_loss, "LOSS_CHECKS", ignored_loss.LOSS_CHECKS + [lambda ctx: fake])
    findings = _findings(trees)
    assert [item.files for item in findings.blockers] == [[".env"], ["x.py"]]


@pytest.mark.parametrize("rels, expected", [
    (["scratch/build/n.md", "scratch/a.md"], ["scratch/a.md", "scratch/build/"]),
    (["scratch/build/n.md"], ["scratch/build/"]),
    (["scratch/x/node_modules/p/i.js"], ["scratch/x/node_modules/"]),
])
def test_regenerable_dir_under_scratch_is_listed_by_name(trees, rels, expected):
    for rel in rels:
        _write(trees[1], rel)
    findings = _findings(trees)
    assert findings.disposable == expected and findings.blockers == []


def test_build_outside_scratch_is_neither_listed_nor_blocking(trees):
    (trees[1] / ".gitignore").write_text("build/\n")
    _write(trees[1], "build/.env")
    findings = _findings(trees)
    assert findings.blockers == [] and findings.disposable == []


@pytest.mark.parametrize("result", [None, LossFinding("個", [])])
def test_check_without_problem_is_not_listed(trees, monkeypatch, result):
    monkeypatch.setattr(ignored_loss, "LOSS_CHECKS", [lambda ctx: result])
    assert _findings(trees).blockers == []


def _rules(trees, text):
    (trees[1] / ".gitignore").write_text(text)


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root 不受權限限制")
@pytest.mark.parametrize("name", ["d", "目錄"])
def test_unreadable_directory_not_ignored_raises(trees, name):
    """目錄本身沒有被忽略：git 結束碼 0，只在 stderr 警告。"""
    folder = _write(trees[1], f"{name}/.env").parent
    folder.chmod(0)
    try:
        with pytest.raises(IgnoredFilesUnavailable, match="could not open directory"):
            _findings(trees)
    finally:
        folder.chmod(0o755)


@pytest.mark.parametrize("name", ["venv", ".venv", ".tox"])
@pytest.mark.parametrize("listed", [True, False])
def test_virtualenv_does_not_block(trees, name, listed):
    """專案沒列時，虛擬環境自帶的 .gitignore 讓 git 逐檔列出。"""
    _rules(trees, f"{name}/\n" if listed else ".env\n")
    _write(trees[1], f"{name}/.gitignore", "*\n")
    _write(trees[1], f"{name}/lib/site-packages/certifi/cacert.pem")
    findings = _findings(trees)
    assert findings.blockers == [] and findings.disposable == []


@pytest.mark.parametrize("rel, blocks", [
    (".claude/plans/build/x.md", True), (".claude/plans/public/x.md", True), ("build/x.pem", False),
    (".claude/plans/__pycache__/x.pyc", False), (".claude/analyses/node_modules/p/i.js", False),
    (".claude/analyses/venv/lib/cacert.pem", False), (".claude/handoff/.tox/a.pem", False),
])
def test_regenerable_names_inside_keep_roots(trees, rel, blocks):
    _rules(trees, ".claude/\nbuild/\n")
    _write(trees[1], rel)
    assert _blocked(_findings(trees)) == ([rel] if blocks else [])


@pytest.mark.parametrize("rel, blocks", [(".envrc", True), (".npmrc", True), ("secret_key.txt", False)])
def test_listed_names(trees, rel, blocks):
    _rules(trees, ".envrc\n.npmrc\nsecret_key.txt\n")
    _write(trees[1], rel)
    assert _blocked(_findings(trees)) == ([rel] if blocks else [])


def test_main_file_linking_into_worktree_blocks(trees):
    main, wt = trees
    _write(wt, ".env", "same")
    (main / ".env").symlink_to(wt / ".env")
    assert _blocked(_findings(trees)) == [".env"]


def test_main_link_with_other_spelling_blocks(trees, tmp_path):
    main, wt = trees
    _write(wt, ".env", "same")
    if not (tmp_path / "WT").exists():
        pytest.skip("檔案系統區分大小寫")
    (main / ".env").symlink_to(tmp_path / "WT" / ".env")
    assert _blocked(_findings(trees)) == [".env"]


def test_brief_names_marks_the_rest():
    names = list("abcdefg")
    assert ignored_loss.brief_names(names) == "a、b、c、d、e，另有 2 個"
    assert ignored_loss.brief_names(names[:5]) == "a、b、c、d、e"

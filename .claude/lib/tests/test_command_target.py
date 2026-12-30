"""lib.command_target：git 命令實際作用的 checkout 解析。"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from lib import command_target
from lib.command_target import (
    UNDECIDED_TARGET_NOTE,
    UNPROVEN,
    CommandTarget,
    GitTargets,
    RepoState,
    checked_checkout_note,
    command_targets,
    git_targets,
    mentions_push,
    leaves_host_checkout,
    proven_git_dirs,
    repo_state,
    resolve_git_targets,
)


def _git(cwd, *args):
    subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.email=t@example.invalid",
         "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True,
    )


@pytest.fixture
def repos(tmp_path):
    base = tmp_path.resolve()
    main, linked, other = base / "main", base / "linked", base / "other"
    for root in (main, other):
        root.mkdir()
        _git(root, "init", "-q")
        _git(root, "commit", "-qm", "base", "--allow-empty")
    _git(main, "worktree", "add", "-q", "-b", "linked-branch", str(linked))
    (main / "sub").mkdir()
    return {"main": str(main), "linked": str(linked), "other": str(other)}


def _resolve(repos, command, cwd="main", subcommands=("commit",)):
    payload = {} if cwd is None else {"cwd": repos.get(cwd, cwd)}
    return resolve_git_targets(command, payload, repos["main"], set(subcommands))


def test_missing_cwd_starts_at_host_root(repos):
    assert _resolve(repos, "git commit", cwd=None) == GitTargets([repos["main"]], False)


def test_cwd_decides_target(repos):
    assert _resolve(repos, "git commit", cwd="linked").roots == [repos["linked"]]


def test_subdirectory_maps_to_checkout_root(repos):
    assert _resolve(repos, "cd sub && git commit").roots == [repos["main"]]


@pytest.mark.parametrize("command", ["", "ls -la", "echo git commit"])
def test_no_invocation_gives_no_target(repos, command):
    assert _resolve(repos, command) == GitTargets([], False)


def test_multiple_targets_deduplicated_in_order(repos):
    command = (f"git -C {repos['linked']} commit && git commit && "
               f"git -C {repos['linked']} commit")
    assert _resolve(repos, command).roots == [repos["main"], repos["linked"]]


def test_subcommand_argument_selects_invocations(repos):
    command = f"git -C {repos['linked']} reset --hard && git commit"
    assert _resolve(repos, command, subcommands=("reset",)).roots == [repos["linked"]]


@pytest.mark.parametrize("command", [
    "GIT_DIR=/x/.git git commit",
    "GIT_WORK_TREE=/x git commit",
    "git --git-dir=/x/.git commit",
    "git --work-tree /x commit",
    'git -C "$R" commit',
    'git commit -m "x',
    "cd /nonexistent; git commit",
])
def test_undecided_falls_back_to_host(repos, command):
    assert _resolve(repos, command, cwd="linked") == GitTargets([repos["main"]], True)


@pytest.mark.parametrize("command", [
    "git -C {other} commit",
    "git -C /nonexistent commit",
    "git -C /tmp/a\x00b commit",
])
def test_other_repo_missing_dir_and_nul_are_excluded(repos, command):
    assert _resolve(repos, command.format(**repos)) == GitTargets([], False)


@pytest.mark.parametrize("command", [
    "bash <<'EOF'\ngit commit -m x\nEOF",
    'out="$(git commit -m x)"; echo "$out"',
    "cat <<'EOF'\ngit commit -m x\nEOF",
    "echo 'x; git commit'",
])
def test_host_expected_keeps_host_when_parser_sees_no_commit(repos, command):
    assert _resolve(repos, command) == GitTargets([], False)
    kept = resolve_git_targets(command, {}, repos["main"], {"commit"}, True)
    assert kept == GitTargets([repos["main"]], False)


@pytest.mark.parametrize("command", [
    "cd {linked} && git commit",
    "cd {linked} && git add -A && git status && git diff && git commit -m 'a; b'",
    '\ncd "{other}" && git commit -m "it\'s && more\nlines"\n',
])
def test_leaves_host_checkout_proven(repos, command):
    assert leaves_host_checkout(command.format(**repos), repos["main"]) is True


@pytest.mark.parametrize("command", [
    "git commit",
    "cd {main} && git commit",
    "cd {main}/sub && git commit",
    "cd sub && git commit",
    "cd {linked}/.. && git commit",
    "cd /nonexistent && git commit",
    "cd {linked} && echo x && git commit",
    "cd {linked} && git -C {main} commit",
    "cd {linked} && git log && git commit",
    "cd {linked} && git commit -m $MSG",
    "cd {linked} && git commit -m `date`",
    "cd {linked} && git commit -m a\\ b",
    "(cd {linked} && git commit)",
    "cd {linked} | git commit",
    "cd {linked} || git commit",
    "cd {linked} && git commit > log",
    "cd {linked} && git commit &",
    "cd {linked} && git commit # note",
    "cd {linked} && git commit -m 'unclosed",
    "! cd {linked} && git commit",
    "cd {linked}; git commit",
    "cd {linked}\ngit commit",
    "cd {linked} &&\ngit commit",
    "cd {linked} && git status; git commit",
    "cd {linked}\r\ngit commit\r\n",
    "cd {other}\r\ngit add .\r\ngit commit",
    "cd {linked}\r; git commit",
    "cd {linked} && git commit\r",
])
def test_leaves_host_checkout_not_proven(repos, command):
    assert leaves_host_checkout(command.format(**repos), repos["main"]) is False


@pytest.mark.parametrize("kind", ["empty-git-dir", "git-file-to-host", "git-symlink-to-host"])
def test_dot_git_that_is_not_a_separate_checkout_is_not_proven(repos, tmp_path, kind):
    host = Path(repos["main"])
    target = tmp_path / "x" if kind == "git-symlink-to-host" else host / "nested"
    target.mkdir()
    if kind == "empty-git-dir":
        (target / ".git").mkdir()
    elif kind == "git-file-to-host":
        (target / ".git").write_text(f"gitdir: {host / '.git'}\n")
    else:
        (target / ".git").symlink_to(host / ".git")
    assert leaves_host_checkout(f"cd {target} && git commit", str(host)) is False


def _init_repo(path):
    path.mkdir()
    _git(path, "init", "-q")


def test_unquoted_glob_target_that_shell_expands_to_host_is_not_proven(repos, tmp_path):
    """shell 把 [h] 展開成 h；字面目錄 [h] 是另一個 repo，h 是連回 host 的 symlink。"""
    target = tmp_path / "[h]"
    _init_repo(target)
    (tmp_path / "h").symlink_to(repos["main"])
    landed = subprocess.run(
        ["/bin/bash", "-c", f"cd {target} && git rev-parse --show-toplevel"],
        capture_output=True, text=True, check=True).stdout.strip()
    assert Path(landed).samefile(repos["main"])
    assert leaves_host_checkout(f"cd {target} && git commit", str(repos["main"])) is False


@pytest.mark.parametrize("name", ["{a,b}", "=cmd"])
def test_unquoted_character_outside_whitelist_is_not_proven(repos, tmp_path, name):
    target = tmp_path / name
    _init_repo(target)
    assert leaves_host_checkout(f"cd {target} && git commit", str(repos["main"])) is False


@pytest.mark.parametrize("name,quote", [("中文目錄", ""), ("a-b_c.d+e,f", ""), ("[h]", "'")])
def test_whitelisted_or_quoted_target_is_proven(repos, tmp_path, name, quote):
    target = tmp_path / name
    _init_repo(target)
    command = f"cd {quote}{target}{quote} && git commit"
    assert leaves_host_checkout(command, str(repos["main"])) is True


@pytest.mark.parametrize("reply", [
    (False, "timeout"), (True, "/only-one-line"), (True, "/a\n/b\n/c")])
def test_git_query_failure_or_odd_output_is_not_proven(repos, monkeypatch, reply):
    monkeypatch.setattr(command_target, "run_git_command", lambda *a, **k: reply)
    command = f"cd {repos['linked']} && git commit"
    assert leaves_host_checkout(command, repos["main"]) is False


def test_rejected_text_does_not_query_git(repos, monkeypatch):
    def _fail(*args, **kwargs):
        raise AssertionError("不該啟動 git 子行程")

    monkeypatch.setattr(command_target, "run_git_command", _fail)
    assert leaves_host_checkout(f"cd {repos['linked']}; git commit", repos["main"]) is False


def test_undecodable_git_file_is_undecided(repos, tmp_path):
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / ".git").write_bytes(b"gitdir: \xff\xfe\n")
    assert _resolve(repos, f"git -C {broken} commit") == GitTargets([repos["main"]], True)


def test_host_is_listed_first(repos):
    command = f"git -C {repos['linked']} commit && git commit"
    assert _resolve(repos, command).roots == [repos["main"], repos["linked"]]


def test_note_states_checkout_and_undecided():
    assert checked_checkout_note("/r") == "被檢查的 checkout：/r"
    assert checked_checkout_note("/r", True).endswith(UNDECIDED_TARGET_NOTE)


# ===== 目標目錄的證明（4.0.0-W1-1064） =====


def _new_repo(path):
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    _git(path, "commit", "-qm", "base", "--allow-empty")
    return path


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """上層目錄下的 main、t1、t2 三個獨立 repo；清掉呼叫者的 GIT_DIR 類環境變數。"""
    for name in command_target._GIT_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    top = tmp_path.resolve() / "top"
    for name in ("main", "t1", "t2"):
        (_new_repo(top / name) / "sub").mkdir()
    (top / "a b").mkdir()
    (top.parent / "alias").symlink_to(top)
    return {"top": str(top), "alias": str(top.parent / "alias"),
            "main": str(top / "main"), "t1": str(top / "t1"), "t2": str(top / "t2")}


def _fill(command, tree):
    """@ 為上層目錄，@ALIAS 為指向它的 symlink。"""
    return command.replace("@ALIAS", tree["alias"]).replace("@", tree["top"])


_HEREDOC_COMMIT = (
    "git -C @/t1 commit -q -m \"$(cat <<'EOF'\nsubject (x)\n\nbody\nEOF\n)\" && git push")

PROVEN_CASES = [
    ("git commit", ["main"]),
    ('git status && git commit -m "x"', ["main"]),
    ('git commit; echo "rc=$?"', ["main"]),
    ("[ -n x ] && git commit", ["main"]),
    ("git add a.py && git commit -m x && git push origin main 2>&1 | tail -3", ["main"]),
    ("git -C @/t1 commit", ["t1"]),
    ("W=@/t1; git -C $W commit", ["t1"]),
    ('W="@/t1"\ngit -C "${W}" add a.py && git -C "$W" commit -m x', ["t1"]),
    ("M=@; W=$M/t1; git -C $W commit", ["t1"]),
    ("W=@/t1 && git -C $W commit", ["t1"]),
    ("git -C @/t1 -c user.name=t -c user.email=t commit -qm i", ["t1"]),
    ("# 說明\ngit -C @/t1 commit", ["t1"]),
    ("mkdir -p @/t1/x && git -C @/t1 commit", ["t1"]),
    ("cd @/t1 && git commit", ["t1"]),
    ("cd @/t1 2>/dev/null && git add a && git commit -m x 2>&1 | tail -1", ["t1"]),
    (_HEREDOC_COMMIT, ["t1"]),
    ("cd @/t1 && git commit; git -C @/t2 commit", ["t1", "t2"]),
    ("git checkout -q x && git commit", ["main"]),
    ("cd @/t1 && git pull -q && git commit", ["t1"]),
    ("git -C @/t1 stash && git -C @/t1 commit", ["t1"]),
    ("git -C @/t1 rebase --onto main x && git -C @/t1 commit", ["t1"]),
    ("git -C @/t1 commit; git -C @/t2 checkout -q x", ["t1"]),
    ('printf \'%s\' "$X"; git -C @/t1 commit', ["t1"]),
]


@pytest.mark.parametrize("command,expected", PROVEN_CASES)
def test_proven_git_dirs(tree, command, expected):
    dirs = proven_git_dirs(_fill(command, tree), ["commit"], tree["main"])
    assert dirs == [tree[name] for name in expected]


@pytest.mark.parametrize("command", [
    'W=@/t1; cd $W && ticket track complete X --as "$Y"',
    'cd @/t1 && git checkout -q x && ticket track complete X --as "$Y"',
])
def test_command_targets_proven(tree, command):
    calls = command_targets(_fill(command, tree), ["ticket"], tree["main"])
    assert [(c.directory, c.unknown) for c in calls] == [(tree["t1"], "")]
    assert calls[0].words[:4] == ["ticket", "track", "complete", "X"]
    assert calls[0].words[-1] is None


def test_git_targets_reports_words_from_subcommand(tree):
    command = f"git -C {tree['t1']} commit -m x && git commit"
    assert git_targets(command, ["commit"], tree["main"]) == [
        CommandTarget(["commit", "-m", "x"], tree["t1"], ""),
        CommandTarget(["commit"], tree["main"], ""),
    ]
    unproven = git_targets('git -C "$R" commit', ["commit"], tree["main"])
    assert unproven == [CommandTarget(["commit"], None, UNPROVEN)]


def test_no_call_gives_empty_list_and_no_proof(tree):
    assert git_targets("git status", ["commit"], tree["main"]) == []
    assert proven_git_dirs("git status", ["commit"], tree["main"]) is None


# (起始目錄, 命令)；清單出處為 4.0.0-W1-1064 的〈沒有證明的案例〉
UNPROVEN_CASES = [
    ("main", 'cd @/t1 && true & git commit; wait'),
    ("main", 'cd @/t1 && sleep 0 & sleep 0.2; git commit'),
    ("main", 'OUT="$(grep -q nope /dev/null)" && cd @/t1; git commit'),
    ("main", 'OUT=`false` && cd @/t1; git commit'),
    ("main", 'f() { cd @/main; }; cd @/t1; f; git commit'),
    ("main", 'cd @/t1; f() { git commit; }; cd @/main; f'),
    ("main", "cd @/t1; eval 'cd @/main'; git commit"),
    ("main", 'cd @/t1; builtin cd @/main; git commit'),
    ("main", 'cd @/t1; command cd @/main; git commit'),
    ("main", 'cd @/t1; X=1 cd @/main; git commit'),
    ("main", 'cd @/t1; time cd @/main; git commit'),
    ("main", "echo 'cd @/main' > @/env.sh; cd @/t1; . @/env.sh; git commit"),
    ("main", 'case b in a) cd @/t1\nesac\ngit commit'),
    ("main", 'case b in a) cd @/t1; true;; b) git commit;; esac'),
    ("t1", '(cd @/main; case a in a) true;; esac; git commit)'),
    ("t1", 'for i in 1 2; do git commit; cd @/main; done'),
    ("main", 'rm -rf @/t1; cd @/t1; git commit'),
    ("main", 'rm -rf @/t1; false && mkdir @/t1; cd @/t1 2>/dev/null; git commit'),
    ("main", 'mv @/t1 @/t9; cd @/t1; git commit'),
    ("main", 'rm -rf @/t1; ln -s @/main @/t1; git -C @/t1 commit'),
    ("main", 'HOME=@/home; cd ~/t1; git commit'),
    ("main", 'CDPATH=@; cd t1; git commit'),
    ("main", 'export CDPATH=@ && cd t1 && git commit'),
    ("t1", 'env -C @/main git commit'),
    ("t1", "find @/main -maxdepth 0 -execdir git -C main commit ';'"),
    ("t1", "find @/main/sub -maxdepth 0 -execdir git commit ';'"),
    ("main", "export GIT_DIR=@/main/.git; bash -c 'git -C @/t1 commit'"),
    ("main", "GIT_DIR=@/main/.git bash -c 'cd @/t1; git commit'"),
    ("main", "eval 'export GIT_DIR=@/main/.git'; git -C @/t1 commit"),
    ("main", 'git -C @/t1 -ccore.worktree=@/main commit'),
    ("main", 'git -C @/a\\ b commit'),
    ("main", 'cd @/a\\ b; git commit'),
    ("main", 'out=`git commit`; cd @/t1; true'),
    ("main", "cat > /dev/null <<'EOF-1'\ncd @/t1\nEOF-1\ngit commit"),
    ("main", 'cat > /dev/null <<\\EOF\ncd @/t1\nEOF\ngit commit'),
    ("main", 'cat > /dev/null <<A <<B\nx\nA\ncd @/t1\nB\ngit commit'),
    ("main", 'export W=@/main; bash -c "W=@/t1; git -C $W commit"'),
    ("main", 'W=$(echo @/main); bash -c "W=@/t1; git -C $W commit"'),
    ("t1", 'echo | cd @/main; git commit'),
    ("main", "git -C @/t1 -c 'alias.x=!cd @/main; git commit' x"),
    ("main", 'cd @/t1 && { cd @/main; } && git commit'),
    ("main", 'cd @/t1; if true; then cd @/main; fi; git commit'),
    ("main", "cd @/t1; trap 'git commit' EXIT; cd @/main"),
    ("main", 'cd @/t1; cd @/main | cat; git commit'),
    ("main", '! cd @/t1; git commit'),
    ("main", 'cd @/t1; exec 3>&1; git commit'),
    ("main", 'set -- @/main; cd $1; git commit'),
    ("main", 'cd @/t1\\\n/sub; git commit'),
    ("main", "echo $'it\\'s'; cd @/t1; echo 'x'; git commit"),
    ("main", 'echo $(date) cd @/t1; git commit'),
    ("main", 'echo $(date) W=@/t1; git -C "$W" commit'),
    ("main", 'false && A=$(date) B=2 && cd @/t1; git commit'),
    ("main", 'false && echo $(date) true && cd @/t1; git commit'),
    ("main", 'echo "$(rm -rf @/t1; ln -s @/main @/t1)"; git -C @/t1 commit'),
    ("main", 'x=$(rm -rf @/t1; ln -s @/main @/t1); git -C @/t1 commit'),
    ("main", 'x="$(rm -rf @/t1)"; cd @/t1; git commit'),
    ("main", 'x="$(cd @/t1 && pwd)"; git commit'),
    ("main", 'x=$(cd @/t1 && pwd); git commit'),
    ("main", 'cd $(echo @/main); git commit'),
    ("main", 'W="$(echo @/main)"; git -C "$W" commit'),
    ("main", 'W=@/t1$(echo /../main); git -C $W commit'),
    ("main", "bash -c 'rm -rf @/t1'; cd @/t1; git commit"),
    ("main", "bash -c 'rm -rf @/t1; ln -s @/main @/t1'; git -C @/t1 commit"),
    ("main", 'echo @/t1 | xargs rm -rf; cd @/t1; git commit'),
    ("main", 'find @/t1 -delete; cd @/t1; git commit'),
    ("main", 'find @/t1 -maxdepth 0 -exec rm -rf {} +; cd @/t1; git commit'),
    ("main", 'python3 -c "import shutil; shutil.rmtree(\'@/t1\')"; cd @/t1; git commit'),
    ("main", 'rm -rf ${TMPL}@/t1; cd @/t1; git commit'),
    ("t1", 'rm -rf @/t1; ln -s @/main @/t1; cd @/t1; git commit'),
    ("t1", 'rm -rf @/t1; ln -s @/main @/t1; git -C @/t1 commit'),
    ("main", 'rm -rf @ALIAS/t1; cd @/t1; git commit'),
    ("main", 'rm -rf @/T1; cd @/t1; git commit'),
    ("main", 'cd @/t2/sub; rm -rf ../../t1; cd @/t1; git commit'),
    ("main", '(rm -rf @/t1); cd @/t1; git commit'),
    ("main", 'rm -rf @/t1 && cd @/t1 || git commit'),
    ("main", 'cd @/t1 && rm -rf @/t1/sub; git commit'),
    ("t1", "env -C @/main bash -c 'git commit'"),
    ("t1", "env -C @/main sh -c 'cd sub; git commit'"),
    ("t1", "env -C @/main -S 'git commit'"),
    ("main", 'env -C @/t1 git -C @/main commit'),
    ("main", 'echo ../main | xargs -I sub git -C @/t1/sub commit'),
    ("main", 'echo @/main | xargs -I% git -C % commit'),
    ("main", "echo @/main | xargs -I% sh -c 'cd %; git commit'"),
    ("main", 'echo x | xargs -n1 git -C @/t1 commit'),
    ("main", "find @/t2 -maxdepth 0 -exec git -C @/t1 commit ';'"),
    ("t1", '(cd @/main; x=a; y=${x%)}; git commit)'),
    ("main", '(cd @/t1; x=a; y=${x//(/}); git commit'),
    ("main", 'echo "${x:-"; cd @/t1; echo "}"; git commit'),
    ("main", 'V="$(case a in a) echo "x; cd @/t1; y";; esac)"; git commit'),
    ("main", 'V="$(echo "a $(echo "b")")"; cd @/t1; git commit'),
    ("main", 'c""d @/t1; git commit'),
    ("t1", 'c""d @/main; git commit'),
    ("main", 'set -o nosuch && cd @/t1; git commit'),
    ("main", 'export 1a=b && cd @/t1; git commit'),
    ("main", 'chdir @/t1; git commit'),
    ("t1", 'foreach i (1 2); git commit; cd @/main; end'),
    ("t1", 'C=cd; $C @/main; git commit'),
    ("t1", "X=eval; $X 'cd @/main'; git commit"),
    ("t1", "X=.; echo 'cd @/main' > @/env.sh; $X @/env.sh; git commit"),
    ("main", '(cd @/t1 && false) || git commit'),
    ("main", '(false || cd @/t1) && git commit'),
    ("main", 'false || cd @/t1 && git commit'),
    ("main", 'cd @/t1 || cd @/t2; git commit'),
    ("main", 'true || cd @/t1; git commit'),
    ("main", '(cd @/t1; true) | cat; git commit'),
    ("main", 'true | (cd @/t1; git commit); git commit'),
    ("main", '(cd @/t1 && (cd @/main; true); git commit); git commit'),
    ("main", 'cd @/t1 && (cd @/main && git commit) && git commit'),
    ("main", '[[ -d x && -d y ]] && cd @/t1; git commit'),
    ("main", '[[ a == (a|b) ]] && cd @/t1; git commit'),
    ("main", '(( 0 )) && cd @/t1; git commit'),
    ("main", 'echo a \\\n# note; cd @/t1\ngit commit'),
    ("main", 'echo $((1<<2))\ncd @/t1\n2\ngit commit'),
    ("main", 'W=@/t1 && (W=@/main; git -C $W commit); git -C $W commit'),
    ("main", 'W=@/t1; export W=@/main; git -C $W commit'),
    ("main", '(W=@/main; true); W=@/t1; git -C $W commit'),
    ("main", 'false | W=@/t1; git -C "$W" commit'),
    ("main", 'git commit -m "$(cat <<\'EOF\'\nfix: it\'s\ncd @/t1\nEOF\n)"; git commit'),
    ("main", "cat <<'EOF' > /dev/null && cd @/t1\nx\nEOF\ngit commit"),
    ("main", 'cat <<EOF > /dev/null; cd @/t1\nEOF x\nEOF\ngit commit'),
    ("main", 'pushd @/t1 >/dev/null; pushd @/main >/dev/null; popd >/dev/null; git commit'),
    ("t2", 'rm -rf @/t1/.git; ln -s @/main/.git @/t1/.git; git -C @/t1 commit'),
    ("main", 'cp -R @/main @/t9; rm -rf @/t1; mv @/t9 @/t1; cd @/t1; git commit'),
    ("main", '(rm -rf @/t1); git commit; cd @/t1; git commit'),
    ("main", 'if true; then rm -rf @/t1; fi; cd @/t1; git commit'),
    ("main", 'if true; then rm -rf @/t1; ln -s @/main @/t1; fi; git -C @/t1 commit'),
    ("main", 'for d in t1; do rm -rf @/$d; done; ln -s @/main @/t1; git -C @/t1 commit'),
    ("main", 'D=@/t1; rm -rf $D; ln -s @/main $D; git -C $D commit'),
    ("main", 'D=@/t1; rm -rf "${D:?}"; ln -s @/main "$D"; git -C $D commit'),
    ("main", 'rm -rf @/t[1]; cd @/t1; git commit'),
    ("main", 'cd @ && rm -rf t1; ln -s main t1; git -C t1 commit'),
    ("main", 'cd @ && rm -rf t1 && ln -s main t1 && cd t1 && git commit'),
    ("main", 'git -C @/t1 commit; rm -rf @/t1; ln -s @/main @/t1; git -C @/t1 commit'),
    ("main", 'unlink @/nope; rsync -a --delete @/nope/ @/t1/; cd @/t1; git commit'),
    ("main", 'perl -e \'rename "@/t1", "@/t9"\'; cd @/t1; git commit'),
    ("main", 'chmod 000 @/t1; cd @/t1; git commit; chmod 755 @/t1'),
    ("main", 'echo `date` cd @/t1; git commit'),
    ("main", "printf '%s\\n' $(date) cd @/t1 && git commit"),
    ("main", 'A=$(date) cd @/t1; git commit'),
    ("main", '[ -n $(date) cd @/t1 ]; git commit'),
    ("main", 'touch $(true) rm -rf @/zz; cd @/t1; git commit'),
    ("main", 'echo <(true) cd @/t1; git commit'),
    ("main", 'echo $(date)$(date) cd @/t1; git commit'),
    ("main", 'a=(x y) cd @/t1; git commit'),
    ("main", 'echo $((1+1)) cd @/t1; git commit'),
    ("main", 'W="@/t1"; git -C "$W"/sub commit'),
    ("main", 'W=@/t1; bash -c "cd $W && git commit"; git commit'),
    ("main", 'W=@/t1; bash -c "cd \'$W\' && git commit"'),
    ("main", "W=@/t1; bash -c 'cd '$W' && git commit'"),
    ("main", 'bash -c "bash -c \'cd @/t1; git commit\'; git commit"; git commit'),
    ("main", 'W=@/t1; git -C "$(echo $W)" commit'),
    ("main", 'W=\'@/t1\'; X="$W"; cd $X; (cd @/main; git commit); git commit'),
    ("main", 'cd @/nope || cd @/t1; git commit'),
    ("main", 'cd @/nope 2>/dev/null || true; cd ../t1; git commit'),
    ("main", 'cd @/t1 && true || true; git commit'),
    ("main", 'false && cd @/t1 && git commit || git commit'),
    ("main", 'false && cd @/t1 | cat; git commit'),
    ("main", '(false && cd @/t1; git commit)'),
    ("main", '( (cd @/t1); git commit ); git commit'),
    ("main", '(cd @/t1) && git commit'),
    ("main", 'cd @/t1 && (true); git commit'),
    ("main", 'false && (true); cd @/t1 && git commit'),
    ("main", 'false && (cd @/t1) && cd @/t2; git commit'),
    ("main", 'if false; then W=@/t1; fi; git -C "$W" commit'),
    ("main", 'while true; do git -C @/t1 commit; break; done; git commit'),
    ("t1", 'env -C@/main git commit'),
    ("t1", 'env -P /usr/bin:/bin:@/bin git commit'),
    ("t1", "nice -n 5 env -C @/main bash -c 'git commit'"),
    ("t1", 'exec env -C @/main git commit'),
    ("main", 'X=git; $X commit'),
    ("main", '"git" commit'),
    ("main", 'g""it commit'),
    ("main", 'echo x | while read y; do git commit; done'),
    ("main", 'if git commit; then :; fi'),
    ("main", 'git -C @/t1 $(true) commit'),
    ("main", 'git -C @/t1 $(echo) commit; git commit'),
    ("main", 'echo "$(git commit)"'),
    ("main", 'echo $(git commit)'),
    ("main", 'x=$(git commit) true'),
    ("main", 'cat <(git commit)'),
    ("main", 'cat <<EOF\n$(git commit)\nEOF'),
    ("main", "bash <<'EOF'\ngit commit\nEOF"),
    ("main", '! git commit'),
    ("main", '{ git commit; }'),
    ("main", "git commit $(cat <<'EOF'\n-m x\nEOF\n)"),
    ("main", 'eval "git commit"'),
    ("main", "find . -maxdepth 0 -exec git commit ';'"),
    ("main", 'bash -c "$(echo git commit)"'),
    ("main", 'S=\'git commit\'; bash -c "$S"'),
    ("main", "S='git commit'; eval $S"),
    ("main", 'git \\\n commit'),
    ("main", 'FOO=1 git commit'),
    ("main", 'case a in a) git commit;; esac'),
    ("main", 'echo a\\\\; git commit'),
    ("main", 'echo \'a\' "b" # git\ngit commit'),
    ("main", 'echo "${x#"a"}"; git commit'),
    ("main", 'date --nope && cd @/t1; git commit'),
    ("main", "printf '%d' abc && cd @/t1; git commit"),
    ("main", 'cd nope; cd ../t1; git commit'),
    ("main", 'cd nope; cd ..; git commit'),
    ("main", 'echo "it\'s"; cd @/t1; git commit'),
    ("main", 'mkdir -p /nope/x && cd @/t1; git commit'),
    ("main", 'W=@/t1; V=$W/sub; cd "$V/.." && git commit'),
    ("main", 'W=@/t1; W2=@/main; cd ${W}2; git commit'),
    ("main", 'W=@/t1; cd $W2; git commit'),
    ("main", 'W=t1; cd @/$W/../main && git commit'),
    ("main", 'git -C @/main checkout -q x && git -C @/main/sub commit'),
    ("main", 'git checkout -q x && git -C @/t1 commit'),
    ("main", 'git -C @/main pull -q && cd @/t1 && git commit'),
    ("main", 'cd @/t1 && git reset -q --hard; git -C @/t2 commit'),
    ("main", 'git -C @/t1 switch -q x; git -C @/t2 stash; git -C @/t2 commit'),
    ("main", 'git -C "$U" checkout -q x; git -C @/t1 commit'),
    ("main", 'W=@/t1; X=-v; printf $X W @/main; git -C $W commit'),
    ("main", 'W=@/t1; X=-v; printf "$X" W @/main; git -C $W commit'),
    ("main", 'W=@/t1; printf "$X" W @/main; git -C $W commit'),
    ("main", '_=@/t1; echo @/main; git -C $_ commit'),
    ("main", 'DIRSTACK=@/t1; git -C "$DIRSTACK" commit'),
    ("main", "git -C @/t1 rebase -x 'git -C @/main commit' HEAD~1 && git -C @/t1 commit"),
    ("main", "git -C @/t1 rebase --exec 'git -C @/main commit' HEAD~1 && git -C @/t1 commit"),
    ("main", "git -C @/t1 rebase '-xgit -C @/main commit' HEAD~1 && git -C @/t1 commit"),
    ("main", 'git -C @/t1 rebase "--exec=git -C @/main commit" HEAD~1 && git -C @/t1 commit'),
    ("main", "git -C @/t1 rebase -ix 'git -C @/main commit' HEAD~1 && git -C @/t1 commit"),
    ("main", "git -C @/t1 rebase --exe 'git -C @/main commit' HEAD~1 && git -C @/t1 commit"),
    ("main", 'X=\'-xgit -C @/main commit\'; git -C @/t1 rebase "$X" HEAD~1 && git -C @/t1 commit'),
    ("main", 'git -C @/t1 rebase "$X" HEAD~1 && git -C @/t1 commit'),
]


@pytest.mark.parametrize("start,command", UNPROVEN_CASES)
def test_not_proven(tree, start, command):
    assert proven_git_dirs(_fill(command, tree), ["commit"], tree[start]) is None


@pytest.mark.parametrize("command", [
    "[ -d @/nope ] && W=@/t1; git -C $W commit",
    "echo a \\; W=@/t1; git -C $W commit",
])
def test_assignment_not_surely_executed_is_not_proven(tree, command):
    assert proven_git_dirs(_fill(command, tree), ["commit"], tree["main"]) is None


def test_self_symlink_after_checkout_is_not_proven(tree):
    (Path(tree["t1"]) / "me").symlink_to(tree["t1"])
    command = _fill("git -C @/t1 checkout -q x && git -C @/t1/me commit", tree)
    assert proven_git_dirs(command, ["commit"], tree["main"]) is None


def test_subdirectory_checkout_is_not_proven(tree):
    command = _fill("git -C @/t1/sub checkout -q x && git -C @/t1/sub commit", tree)
    assert proven_git_dirs(command, ["commit"], tree["main"]) is None


def test_command_targets_after_checkout_elsewhere_is_not_proven(tree):
    command = _fill("git checkout -q x && cd @/t1 && ticket track complete X", tree)
    calls = command_targets(command, ["ticket"], tree["main"])
    assert [c.directory for c in calls] == [None]


@pytest.mark.parametrize("command", [
    "GIT_DIR=@/main/.git git -C @/t1 commit",
    "GIT_WORK_TREE=@/main git -C @/t1 commit",
    "git -C @/t1 --git-dir=@/main/.git commit",
    "git -C @/t1 --work-tree=@/main commit",
    "git -C @/t1 -c core.worktree=@/main commit",
])
def test_target_override_in_command_is_not_proven(tree, command):
    assert proven_git_dirs(_fill(command, tree), ["commit"], tree["main"]) is None


@pytest.mark.parametrize("name", ["GIT_DIR", "GIT_WORK_TREE"])
def test_target_override_in_environment_is_not_proven(tree, monkeypatch, name):
    command = f"git -C {tree['t1']} commit"
    assert proven_git_dirs(command, ["commit"], tree["main"]) == [tree["t1"]]
    monkeypatch.setenv(name, tree["main"])
    assert git_targets(command, ["commit"], tree["main"]) is None


@pytest.mark.parametrize("command,expected", [
    ('git commit -m "x', None),
    ("git commit \x01", None),
    ("git commit $(", None),
    ("", []),
])
def test_git_targets_never_raises(tree, command, expected):
    assert git_targets(command, ["commit"], tree["main"]) == expected


def test_internal_error_is_unproven_and_logged(tree, monkeypatch, caplog):
    def _boom(command):
        raise RuntimeError("boom")

    monkeypatch.setattr(command_target, "_parse", _boom)
    assert git_targets("git commit", ["commit"], tree["main"]) is None
    assert "boom" in caplog.text


# ----- repo_state -----


@pytest.fixture
def area(tmp_path, monkeypatch):
    """main 在暫存區外；暫存區（temp）只含拋棄式目錄。"""
    base = tmp_path.resolve()
    main, temp = _new_repo(base / "main"), base / "temp"
    t1 = _new_repo(temp / "t1")
    monkeypatch.setenv("HOOK_TEST_TEMP_ROOT", str(temp))
    return {"base": base, "main": main, "temp": temp, "t1": t1}


def _state(directory, host):
    return repo_state(str(directory), str(host))


def test_independent_repo_in_temp_area_is_disposable(area):
    assert _state(area["t1"], area["main"]) == RepoState(True, False)


def test_untracked_file_is_dirty_despite_config(area):
    _git(area["t1"], "config", "status.showUntrackedFiles", "no")
    (area["t1"] / "new").write_text("x")
    assert _state(area["t1"], area["main"]) == RepoState(True, True)


@pytest.mark.parametrize("kind", ["main", "linked-worktree", "non-repo"])
def test_host_and_non_repo_are_not_disposable(area, kind):
    target = area["main"]
    if kind == "linked-worktree":
        target = area["temp"] / "linked"
        _git(area["main"], "worktree", "add", "-q", "-b", "b", str(target))
    elif kind == "non-repo":
        target = area["temp"] / "plain"
        target.mkdir()
    assert _state(target, area["main"]).disposable is False


@pytest.mark.parametrize("shared", [("refs", "objects"), ("refs",), ("objects",)])
def test_shared_store_with_host_is_not_disposable(area, shared):
    work = _new_repo(area["temp"] / "workdir")
    assert _state(work, area["main"]).disposable is True
    for name in shared:
        shutil.rmtree(work / ".git" / name)
        (work / ".git" / name).symlink_to(area["main"] / ".git" / name)
    assert _state(work, area["main"]).disposable is False


@pytest.mark.parametrize("kind", ["t1", "submodule", "host-is-submodule", "nested"])
def test_nothing_is_disposable_when_host_is_in_temp_area(area, monkeypatch, kind):
    main = area["main"]
    _git(main, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
         str(area["t1"]), "mod")
    target, host = {
        "t1": (area["t1"], main),
        "submodule": (main / "mod", main),
        "host-is-submodule": (main, main / "mod"),
        "nested": (_new_repo(main / "nested"), main),
    }[kind]
    monkeypatch.setenv("HOOK_TEST_TEMP_ROOT", str(area["base"]))
    assert _state(target, host).disposable is False


@pytest.mark.parametrize("tempdir,path", [
    (os.path.expanduser("~"), os.path.expanduser("~/x")),
    ("/", "/usr/x"),
])
def test_temp_dir_outside_system_parents_is_ignored(monkeypatch, tempdir, path):
    monkeypatch.delenv("HOOK_TEST_TEMP_ROOT", raising=False)
    monkeypatch.setattr(tempfile, "tempdir", tempdir)
    assert command_target._in_temp_area(os.path.realpath(path)) is False


def test_path_under_system_temp_dir_is_in_temp_area(monkeypatch):
    monkeypatch.delenv("HOOK_TEST_TEMP_ROOT", raising=False)
    system = os.path.realpath(tempfile.gettempdir())
    assert command_target._in_temp_area(os.path.join(system, "x")) is True


@pytest.mark.parametrize("command,expected", [
    ("git commit -m x && git push", True),
    ("git commit -m x; $G push -q", True),
    ('git commit -m x && git -C "$(a | b)" push', True),
    ("git commit -m x; ./push_all.sh", True),
    ("git commit -m x; sh pre-push2", True),
    ("git commit -m x; version-release finish", True),
    ("git commit -m x; python3 scripts/version_release.py finish", True),
    ("pushd /x && git commit -m x", False),
    ("git commit -m 'pushed'", False),
    ("git commit -m x", False),
])
def test_mentions_push(command, expected):
    assert mentions_push(command) is expected

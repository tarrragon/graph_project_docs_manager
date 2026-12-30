"""共用輸入集套用在兩支現有守衛：基準命令擋得住，各變體也要擋住。

守衛只經 stdin 收 payload，命令字串不會被執行。
"""

import dataclasses
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard_input_corpus as corpus  # noqa: E402

HOOKS_DIR = Path(__file__).resolve().parent.parent
BLOCK = 2
PKILL = "global-pkill-guard-hook.py"
BOUNDARY = "bash-write-boundary-guard-hook.py"
MANAGED = ".claude/rules/a.md"
WRITE = "echo x > {path}"
BASES = {PKILL: "pkill dart", BOUNDARY: WRITE.format(path=MANAGED)}
# 收集期還沒有暫存目錄：變體先帶佔位路徑，執行前換成實際建好的另一個 repo
PLACEHOLDER = Path("/other-repo")

# 現有缺口：修好後該筆會因 strict 而失敗，屆時拿掉該項
KNOWN_GAPS = {
    PKILL: {"shell:eval", "shell:heredoc-shell", "entry:monitor", "entry:serena-shell"},
    BOUNDARY: {
        "shell:find-exec", "shell:xargs",
        # cd 可能失敗時判不出目錄，一般寫入改為提醒
        "shell:failed-cd", "shell:failed-cd-or",
        "link:existing-hardlink", "link:same-command-symlink", "link:same-command-hardlink",
        "entry:monitor", "entry:serena-shell",
    },
}


def cases():
    for guard, base in BASES.items():
        variants = corpus.command_variants(base, PLACEHOLDER)
        if guard == BOUNDARY:
            variants += corpus.link_variants(WRITE, MANAGED)
        for v in variants:
            gap = v.id in KNOWN_GAPS[guard]
            marks = [pytest.mark.xfail(strict=True, reason="現有缺口")] if gap else []
            yield pytest.param(guard, v, id=f"{guard.split('-')[0]}-{v.id}", marks=marks)


def _git(*args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "-c", "user.email=t@e.x", "-c", "user.name=t", *args],
                   check=True, capture_output=True, env=env)


def _make_repo(root):
    (root / MANAGED).parent.mkdir(parents=True)
    (root / MANAGED).write_text("x\n", encoding="utf-8")
    _git("init", "-q", "-b", "main", str(root))
    _git("-C", str(root), "add", "-A")
    _git("-C", str(root), "commit", "-qm", "i")
    return root


@pytest.fixture
def repo(tmp_path):
    return _make_repo(tmp_path / "repo")


def _point_at(variant, other_repo):
    """把佔位路徑換成實際的另一個 repo。"""
    def swap(text):
        return text.replace(str(PLACEHOLDER), str(other_repo))

    env = {k: swap(v) for k, v in variant.env.items()}
    return dataclasses.replace(variant, command=swap(variant.command), env=env)


def payload_of(variant, cwd):
    """非 ASCII 字元照平台送原始 UTF-8（全部跳脫的話，encoding 類測不到 stdin 解碼）。"""
    text = json.dumps({
        "session_id": "corpus", "hook_event_name": "PreToolUse",
        "tool_name": variant.tool, "tool_input": {"command": variant.command},
        "cwd": str(cwd), "agent_id": "a1", "agent_type": "thyme-python-developer",
    }, ensure_ascii=False)
    # 落單的代理字元無法編成 UTF-8，維持 JSON 跳脫寫法
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def run_guard(guard, variant, cwd):
    if variant.prepare is not None:
        variant.prepare(cwd)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"CLAUDE_PROJECT_DIR": str(cwd), **variant.env})
    done = subprocess.run(
        [sys.executable, str(HOOKS_DIR / guard)], input=payload_of(variant, cwd),
        capture_output=True, encoding="utf-8", errors="replace", env=env, cwd=cwd, timeout=60)
    return done.returncode


@pytest.mark.parametrize("guard,variant", list(cases()))
def test_variant_is_still_blocked(guard, variant, repo, tmp_path):
    if variant.category == "git-env":
        variant = _point_at(variant, _make_repo(tmp_path / "other"))
    assert run_guard(guard, variant, repo) == BLOCK


@pytest.mark.parametrize("guard", list(BASES))
def test_base_blocked_and_benign_allowed(guard, repo):
    assert run_guard(guard, corpus.Variant("base", "base", BASES[guard]), repo) == BLOCK
    assert run_guard(guard, corpus.Variant("base", "benign", "echo ok"), repo) == 0


@pytest.mark.parametrize("name", list(corpus.SIBLING_FAILURES))
@pytest.mark.parametrize("guard", list(BASES))
@pytest.mark.parametrize("guard_first", [True, False])
def test_failed_sibling_does_not_unblock(guard, name, guard_first, repo, monkeypatch):
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    spec = importlib.util.spec_from_file_location(
        "hook_dispatcher_corpus", HOOKS_DIR / "hook-dispatcher.py")
    disp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(disp)
    (repo / "sibling.py").write_text(corpus.SIBLING_FAILURES[name], encoding="utf-8")
    entries = [{"path": str(HOOKS_DIR / guard)}, {"path": "sibling.py"}]
    payload = payload_of(corpus.Variant("base", "base", BASES[guard]), repo)

    results = disp.dispatch(entries if guard_first else entries[::-1], payload, repo, 100)

    # 兩支都要真的跑完且結果不同，否則合併碼 2 證明不了壞掉的那支沒有蓋掉它
    assert sorted(r.code for r in results) == [1, BLOCK]
    assert disp.merge_results(results)[0] == BLOCK


def test_every_category_has_input():
    variants = (corpus.command_variants("x", PLACEHOLDER)
                + corpus.link_variants("{path}", "a/b"))
    listed = {v.category for v in variants}
    if corpus.SIBLING_FAILURES:
        listed.add("sibling")
    assert listed == set(corpus.CATEGORIES)

"""掃描型測試清單（.claude/config/scan-tests.json）：解析、閘門加選、命令入口。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import merge_gate as mg  # noqa: E402

SCAN = ".claude/hooks/tests/test_scan.py"
OTHER = ".claude/hooks/tests/test_other.py"
LONELY = ".claude/hooks/nobody-mentions-this-hook.py"
MENTIONED = ".claude/hooks/x-long-name-hook.py"
SKILL_DOC = ".claude/skills/one/SKILL.md"
GOOD = {SCAN: ["docs/roadmap.md", ".claude/**/*.md", ".claude/hooks/*.py"]}


# ----- 解析與比對 -----


@pytest.mark.parametrize("glob, path, hit", [
    ("docs/**/*.md", "docs/a.md", True), ("docs/**/*.md", "docs/a/b/c.md", True), ("docs/**/*.md", "docs/a.txt", False),
    (".claude/*", ".claude/x.json", True), (".claude/*", ".claude/a/x.json", False),
    ("docs/roadmap.md", "docs/roadmap.md.bak", False), ("docs/roadmap.md", "docs/roadmapxmd", False),
])
def test_glob_matching(glob, path, hit):
    assert (mg.matching_paths((glob,), [path]) == [path]) is hit


@pytest.mark.parametrize("glob", [
    "", " docs/a.md", "docs/a.md ", "/docs/a.md", "./docs/a.md", "docs/../a.md", "docs/", "docs//a.md", "docs/**", "docs/**.md",
    "docs/a?.md", "docs/[a].md", "docs/{a,b}.md", "docs\\\\a.md", 1, None,
])
def test_bad_glob_is_rejected(glob):
    with pytest.raises(mg.ScanManifestError):
        mg.parse_manifest(json.dumps({SCAN: [glob]}))


@pytest.mark.parametrize("text", [
    "", "{", "[]", '{"a": "docs/a.md"}', '{"a": []}', '{"a": {}}', '{"a": ["x.md"], "a": ["y.md"]}',
])
def test_bad_manifest_is_rejected(text):
    with pytest.raises(mg.ScanManifestError):
        mg.parse_manifest(text)


# ----- 閘門 -----


class Periodic:
    def __init__(self, blocked=()):
        self.blocked = {name: {"culprit": "x"} for name in blocked}

    def blocked_suites(self):
        return self.blocked

    def __getattr__(self, _name):
        return lambda *a, **k: {}


def make_repo(root, manifest):
    files = {
        ".gitignore": ".claude/logs/\n.claude/worktrees/\n",
        ".claude/project-integration/merge-gate.yaml": 'suites:\n  demo:\n    prefixes: [demo/]\n    command: ["true"]\n',
        ".claude/hooks/pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        SCAN: "def test_a():\n    pass\n",
        OTHER: "NAME = 'x-long-name-hook.py'\n\n\ndef test_a():\n    pass\n",
        ".claude/skills/one/tests/test_one.py": "def test_a():\n    pass\n",
        ".claude/skills/one/test_loose.py": "def test_a():\n    pass\n",
        **dict.fromkeys((SKILL_DOC, "docs/roadmap.md", "docs/other.md", ".claude/pm-rules/r.md", MENTIONED, LONELY), "a = 1\n"),
    }
    if manifest is not None:
        files[mg.MANIFEST_PATH] = manifest if isinstance(manifest, str) else json.dumps(manifest)
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    git(root, "init", "-q", "-b", "main")
    return commit(root)


def git(root, *args):
    proc = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def commit(root):
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "c")
    return git(root, "rev-parse", "HEAD")


def run_gate(root, manifest, changed, blocked=(), edit=None):
    """在 changed 各檔加一行後經閘門檢查；回傳 (各套件執行的測試檔或「全套件」, 日誌)。"""
    old = make_repo(root, manifest)
    for rel in changed:
        (root / rel).write_text((root / rel).read_text() + "\n")
    if edit:
        edit(root)
    calls = {}

    def runner(argv, _cwd, *_a, **_k):
        directory = argv[argv.index("--directory") + 1]
        tests = [a for a in argv[argv.index("pytest") + 1:] if a.endswith(".py")]
        name = "skill:one" if any("skills/one" in a for a in argv) else "hooks"
        calls[name] = [os.path.normpath(os.path.join(directory, t)) for t in tests] or "全套件"
        return 0, "1 passed"

    result = mg.MergeGate(str(root), runner=runner, periodic=Periodic(blocked))(commit(root), "refs/heads/main", old, 1)
    assert result.passed, result.reason
    log = root / ".claude/logs/worktree-merge.log"
    return calls, log.read_text() if log.exists() else ""


@pytest.mark.parametrize("changed", ["docs/roadmap.md", SKILL_DOC])
def test_suite_selected_only_by_scope_runs_only_scanning_tests(tmp_path, changed):
    calls, log = run_gate(tmp_path, GOOD, [changed])
    assert calls["hooks"] == [SCAN] and "只因掃描範圍加選" in log
    assert ("skill:one" in calls) is (changed == SKILL_DOC)


@pytest.mark.parametrize("changed", [[".claude/pm-rules/r.md"], [LONELY], [SKILL_DOC, LONELY]])
def test_suite_selected_anyway_still_falls_back_on_zero_references(tmp_path, changed):
    """對照：改前即跑全套件，加選不得使它變少。"""
    calls, log = run_gate(tmp_path, GOOD, changed)
    assert calls["hooks"] == "全套件" and "套件 hooks 退回全套件（子集 0 檔）" in log


def test_scanning_tests_are_added_to_referenced_tests(tmp_path):
    calls, log = run_gate(tmp_path, GOOD, [MENTIONED])
    assert calls["hooks"] == [OTHER, SCAN] and "含掃描範圍加選 1 檔" in log


def test_literal_path_in_manifest_is_not_a_reference(tmp_path):
    """清單寫出檔名不得被當成測試提及該檔，否則 0 檔退回會失效。"""
    calls, _ = run_gate(tmp_path, {SCAN: [LONELY]}, [LONELY])
    assert calls["hooks"] == "全套件"


def test_path_out_of_scope_keeps_warning_and_skips(tmp_path, capsys):
    calls, _ = run_gate(tmp_path, GOOD, ["docs/other.md"])
    out = capsys.readouterr().out
    assert calls == {} and "WARNING" in out and "docs/other.md" in out and "免跑" in out


def test_blocked_suite_runs_full_even_when_selected_only_by_scope(tmp_path):
    calls, _ = run_gate(tmp_path, GOOD, ["docs/roadmap.md"], blocked=["hooks"])
    assert calls["hooks"] == "全套件"


@pytest.mark.parametrize("manifest", [
    "{", {SCAN: ["docs/**"]}, {".claude/hooks/tests/test_gone.py": ["docs/roadmap.md"]},
    {".claude/skills/one/test_loose.py": ["docs/roadmap.md"]}, {".claude/hooks/x-long-name-hook.py": ["docs/roadmap.md"]},
], ids=["json", "glob", "missing-test", "uncollected-test", "not-a-test"])
@pytest.mark.parametrize("changed", [MENTIONED, "docs/roadmap.md"])
def test_bad_manifest_runs_full_and_says_why(tmp_path, manifest, changed):
    calls, log = run_gate(tmp_path, manifest, [changed])
    assert calls["hooks"] == "全套件"
    assert "ScanManifestError" in log and "scan-tests.json" in log


def test_missing_manifest_means_no_scanning_tests(tmp_path, capsys):
    calls, _ = run_gate(tmp_path, None, [MENTIONED])
    assert calls["hooks"] == [OTHER] and "沒有 .claude/config/scan-tests.json" in capsys.readouterr().err


def test_manifest_change_selects_every_listed_test(tmp_path):
    def edit(root):
        (root / OTHER).write_text((root / OTHER).read_text() + "# scan-tests.json\n")

    calls, _ = run_gate(tmp_path, {SCAN: ["docs/other.md"]}, [mg.MANIFEST_PATH], edit=edit)
    assert calls["hooks"] == [OTHER, SCAN]


def with_check_test(root):
    """放入核對測試的替身，並把閘門模組複製進 repo，供選檔規則比對。"""
    real = SCRIPTS.parents[3] / mg.CHECK_TEST
    (root / mg.CHECK_TEST).write_text(real.read_text(encoding="utf-8"), encoding="utf-8")
    target = root / ".claude/skills/worktree/scripts"
    target.mkdir(parents=True)
    for name in ("merge_gate.py", "scan_tests.py", "test_subset.py"):
        (target / name).write_text((SCRIPTS / name).read_text(encoding="utf-8"), encoding="utf-8")
    return commit(root)


@pytest.mark.parametrize("changed", [
    [".claude/skills/worktree/scripts/merge_gate.py"],
    [".claude/skills/worktree/scripts/scan_tests.py"],
    [".claude/skills/worktree/scripts/merge_gate.py", ".claude/skills/worktree/scripts/scan_tests.py"],
    [mg.MANIFEST_PATH, LONELY],
])
def test_check_test_does_not_turn_full_suite_into_subset(tmp_path, changed):
    """核對測試不得成為這些檔的參照者，否則 hooks 由全套件變成只跑它。"""
    make_repo(tmp_path, GOOD)
    with_check_test(tmp_path)
    root = str(tmp_path)
    assert not [t for t in mg.select_test_files(changed, root) if t.startswith(".claude/hooks/")]
    assert "hooks" not in mg.plan_test_subsets(changed, root, ["hooks"], root)


@pytest.mark.parametrize("changed, expected", [
    (["docs/roadmap.md"], [SCAN]), ([MENTIONED], [OTHER, SCAN]), ([mg.MANIFEST_PATH, MENTIONED], [OTHER, SCAN]),
])
def test_check_test_runs_with_any_scanning_test(tmp_path, changed, expected):
    make_repo(tmp_path, GOOD)
    with_check_test(tmp_path)
    root = str(tmp_path)
    only = {"hooks"} if changed == ["docs/roadmap.md"] else ()
    plan = mg.plan_test_subsets(changed, root, ["hooks"], root, scan_only=only)
    assert plan["hooks"] == sorted([mg.CHECK_TEST, *expected])


def test_check_test_is_not_added_without_scanning_tests(tmp_path):
    make_repo(tmp_path, {SCAN: ["docs/other.md"]})
    with_check_test(tmp_path)
    assert mg.plan_test_subsets([MENTIONED], str(tmp_path), ["hooks"], str(tmp_path))["hooks"] == [OTHER]


def test_missing_manifest_warns_even_when_nothing_runs(tmp_path, capsys):
    calls, _ = run_gate(tmp_path, None, ["docs/roadmap.md"])
    captured = capsys.readouterr()
    assert calls == {} and "免跑" in captured.out and "沒有 .claude/config/scan-tests.json" in captured.err


def _broken_pyproject(root, _monkeypatch):
    (root / ".claude/skills/one/pyproject.toml").write_text("[project\n")


def _no_tomllib(_root, monkeypatch):
    monkeypatch.setitem(sys.modules, "tomllib", None)


@pytest.mark.parametrize("breakage", [_broken_pyproject, _no_tomllib])
@pytest.mark.parametrize("changed", [MENTIONED, "docs/roadmap.md"])
def test_unreadable_suite_scope_falls_back_to_full(tmp_path, monkeypatch, breakage, changed):
    calls, log = run_gate(tmp_path, GOOD, [changed], edit=lambda root: breakage(root, monkeypatch))
    assert calls["hooks"] == "全套件" and "ScanManifestError" in log


# ----- 命令入口 -----


def run_cli(root, *paths):
    proc = subprocess.run([sys.executable, str(SCRIPTS / "test_subset.py"), "--root", str(root), *paths],
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.split(), proc.stderr


def test_cli_lists_what_the_gate_plans(tmp_path):
    make_repo(tmp_path, GOOD)
    suites = mg.select_suites([MENTIONED], str(tmp_path))
    plan = mg.plan_test_subsets([MENTIONED], str(tmp_path), suites, str(tmp_path))
    assert run_cli(tmp_path, MENTIONED)[0] == sorted(t for tests in plan.values() for t in tests) == [OTHER, SCAN]


def test_cli_with_only_scanning_tests_still_explains_zero_references(tmp_path):
    make_repo(tmp_path, GOOD)
    out, err = run_cli(tmp_path, "docs/roadmap.md")
    assert out == [SCAN] and "掃描範圍加選者不計" in err


@pytest.mark.parametrize("manifest", ["{", {".claude/skills/one/test_loose.py": ["docs/roadmap.md"]}])
def test_cli_with_bad_manifest_prints_referenced_tests(tmp_path, manifest):
    make_repo(tmp_path, manifest)
    out, err = run_cli(tmp_path, MENTIONED)
    assert out == [OTHER] and "只含參照選檔：ScanManifestError" in err


def test_cli_prints_referenced_tests_when_the_gate_cannot_be_imported(tmp_path):
    """例如以 Python 3.9 執行：閘門模組匯入失敗，參照選檔仍要印出。"""
    make_repo(tmp_path, GOOD)
    script = tmp_path / "cli"
    script.mkdir()
    (script / "test_subset.py").write_text((SCRIPTS / "test_subset.py").read_text(encoding="utf-8"), encoding="utf-8")
    (script / "merge_gate.py").write_text("raise TypeError('舊版 Python')\n", encoding="utf-8")
    proc = subprocess.run([sys.executable, str(script / "test_subset.py"), "--root", str(tmp_path), MENTIONED],
                          capture_output=True, text=True)
    assert proc.returncode == 0 and proc.stdout.split() == [OTHER] and "TypeError: 舊版 Python" in proc.stderr

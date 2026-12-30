"""
Test: workspace-wipe-guard-hook，目標判不出與補齊的清空寫法

自 test_workspace_wipe_guard_hook.py 分出，使兩檔各自低於 hooks-test-gate 的單檔上限；
輔助函式由原檔匯入。
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.test_workspace_wipe_guard_hook import (
    _checked_line,
    _checkout_pair,
    _detect_operation,
    _init_repo,
    _run_target_hook,
    hook_module,
    two_repos,  # noqa: F401  pytest fixture
)


# ============================================================================
# 目標判不出與補齊的清空寫法：session checkout 乾淨、另一個 checkout 有未提交變更
# ============================================================================


_UNDECIDED_FORMS = [
    "cd {main} || exit 1; git reset --hard",
    "cd {main} 2>/dev/null; git reset --hard",
    "cd $X; git -C {main} reset --hard",
    "git --git-dir={main}/.git --work-tree={main} reset --hard",
    "GIT_DIR={main}/.git GIT_WORK_TREE={main} git reset --hard",
    "export GIT_DIR={main}/.git GIT_WORK_TREE={main}; git reset --hard",
    "git -c core.worktree={main} reset --hard",
    "env -C {main} git reset --hard",
    "env --chdir={main} git reset --hard",
    'R={main}; git -C "$R" reset --hard',
    'git -C "$R" reset --hard',
    "cd {main} && cd {wt} && cd - && git reset --hard",
    'git -C {main} reset --hard "',
    # 由 shell、xargs、find 展開的目錄
    "cd {main}* && git reset --hard",
    "git -C {main}/../ma?n reset --hard",
    "git -C {main}/../[m]ain reset --hard",
    "echo {main} | xargs -I{{}} git -C {{}} reset --hard",
    "find {main} -maxdepth 0 -exec git -C {{}} reset --hard \\;",
]
_ADDED_WIPES = [
    "checkout -f", "checkout -qf main", "checkout -f -B main", "switch -f main",
    "switch --discard-changes main", "reset --merge", "checkout -- :/", "restore ./",
    "restore :/", "submodule foreach 'git reset --hard'",
    "submodule foreach --recursive git clean -fd",
    # 結尾的 `--` 不限制任何路徑
    "checkout -f main --", "checkout -f --", "switch -f main --", "clean -fd --",
]


class TestWipeTargetNotSessionCheckout:
    @pytest.mark.parametrize("template", _UNDECIDED_FORMS)
    def test_undecided_target_denied(self, monkeypatch, capsys, tmp_path, template):
        main_repo, wt = _checkout_pair(tmp_path, dirty="main")
        command = template.format(main=main_repo, wt=wt)
        assert _run_target_hook(monkeypatch, command, main_repo, str(wt)) == 2
        if template.startswith('git -C "$R'):
            assert "判不出這個操作作用在哪個 checkout" in capsys.readouterr().err

    @pytest.mark.parametrize("operation", _ADDED_WIPES)
    def test_added_operation_denied(self, monkeypatch, capsys, tmp_path, operation):
        main_repo, wt = _checkout_pair(tmp_path, dirty="main")
        command = f"git -C {main_repo} {operation}"
        assert _run_target_hook(monkeypatch, command, main_repo, str(wt)) == 2
        assert _checked_line(main_repo) in capsys.readouterr().err

    @pytest.mark.parametrize(
        "operation",
        ["checkout -bf", "checkout main", "checkout -f -- f.txt", "switch main",
         "reset --keep HEAD", "submodule update", "submodule foreach 'git status'"],
    )
    def test_operation_keeping_changes_not_detected(self, operation):
        assert _detect_operation(f"git {operation}") is None

    @pytest.mark.parametrize("command", [
        "git -C {main} restore . 2>&1",
        "git -C {main} restore . 2>&1 | tail -3",
        "git -C {main} restore .>out.txt",
        "git -C {main} checkout . 2>/dev/null",
        "git -C {main} checkout -- . >/dev/null 2>&1",
        "git -C {main} checkout -- . &>/dev/null",
        "git -C {main} restore . &>> out.txt",
        "git -C {main} restore . >| out.txt",
        "git -C {main} restore :/ 2>&-",
        "git -C {main} restore . < /dev/null",
        "bash -c 'git -C {main} restore . 2>&1'",
        "git -C {main} submodule foreach 'git restore . 2>&1'",
        # 寫在 git 與子命令之間
        "git -C {main} 2>/dev/null restore .",
        "git >/dev/null 2>&1 -C {main} reset --hard",
        # 對照：原本就偵測得到
        "git -C {main} reset --hard 2>&1",
        "git -C {main} clean -fd > out.txt",
        "git -C {main} restore 2>/dev/null .",
    ])
    def test_redirect_does_not_hide_operation(self, monkeypatch, tmp_path, command):
        main_repo, wt = _checkout_pair(tmp_path, dirty="main")
        assert _run_target_hook(monkeypatch, command.format(main=main_repo), main_repo, str(wt)) == 2

    @pytest.mark.parametrize("command", [
        "git restore a.txt 2>&1",
        "git restore --staged . 2>&1",
        "git checkout main 2>/dev/null",
        "git clean -n 2>&1",
        "git stash list 2>&1",
        "git clean -fd -- a > out.txt",
        "git restore -- 'a > .'",
        "git restore '>' a.txt",
        "git clean -f '>' -- a.txt",
        'echo "git 2>/dev/null restore . 2>&1"',
        'git commit -m "note git > a stash"',
        "git" + " --no-pager" * 60 + " log",  # 比對樣式不得隨旗標數指數回溯
    ])
    def test_redirect_adds_no_false_detection(self, monkeypatch, tmp_path, command):
        """重導向或引號內的 `>` 不使其他操作被當成清空。"""
        main_repo, _ = _checkout_pair(tmp_path, dirty="main")
        assert _run_target_hook(monkeypatch, command, main_repo, str(main_repo)) == 0

    @pytest.mark.parametrize("session", ["other", "case"])
    def test_main_checkout_not_taken_for_other_repo(self, monkeypatch, tmp_path, session):
        """session 在另一個 repo，或命令以不同大小寫寫主 checkout 的路徑。"""
        main_repo, wt = _checkout_pair(tmp_path, dirty="main")
        other = _init_repo(tmp_path / "other")
        target = main_repo if session == "other" else tmp_path / "MAIN"
        if not target.exists():
            pytest.skip("檔案系統區分大小寫")
        cwd = other if session == "other" else wt
        assert _run_target_hook(monkeypatch, f"git -C {target} reset --hard", main_repo, str(cwd)) == 2

    @pytest.mark.parametrize("session", ["other", "wt"])
    def test_independent_repo_still_allowed(self, monkeypatch, tmp_path, session):
        """對照：目標明確為獨立 repo 時照舊放行。"""
        main_repo, wt = _checkout_pair(tmp_path, dirty="main")
        other, third = _init_repo(tmp_path / "other"), _init_repo(tmp_path / "third")
        cwd = other if session == "other" else wt
        assert _run_target_hook(monkeypatch, f"git -C {third} reset --hard", main_repo, str(cwd)) == 0

    def test_non_wiping_call_target_not_checked(self, monkeypatch, tmp_path):
        main_repo, wt = _checkout_pair(tmp_path, dirty="main")
        command = f"git -C {main_repo} stash list; git reset --hard"
        assert _run_target_hook(monkeypatch, command, main_repo, str(wt)) == 0

    def test_scan_only_call_beside_other_repo_denied(self, monkeypatch, tmp_path):
        main_repo, _ = _checkout_pair(tmp_path, dirty="main")
        other = _init_repo(tmp_path / "other")
        command = f"git -C {other} reset --hard; setsid git reset --hard"
        assert _run_target_hook(monkeypatch, command, main_repo, str(main_repo)) == 2

    @pytest.mark.parametrize("template", [
        "git -C {wt} clean -fd", "git -C {wt} clean -fdx", "git -C {wt} clean -fX", "cd {wt} && git clean -fd",
    ])
    def test_clean_also_checks_session_checkout(self, monkeypatch, tmp_path, template):
        """沒有派發、目標 worktree 只有未追蹤檔、session 所在 checkout 有未提交變更：照舊擋下。"""
        main_repo, wt = _checkout_pair(tmp_path, dirty="main")
        (wt / "new.txt").write_text("work\n")
        assert _run_target_hook(monkeypatch, template.format(wt=wt), main_repo, str(main_repo)) == 2

    @pytest.mark.parametrize("operation", [
        "reset --hard main", "checkout main -- .", "restore --source=main .", "reset --hard", "stash -u",
    ])
    def test_wipe_over_untracked_file_checks_session_checkout(self, monkeypatch, tmp_path, operation):
        """沒有派發、session 所在 checkout 有未提交變更：worktree 的未追蹤檔會被 main 的同名檔覆寫，擋下。"""
        main_repo, wt = _checkout_pair(tmp_path, dirty="main")
        (main_repo / "note.md").write_text("main version\n")
        for args in (["add", "note.md"], ["commit", "-qm", "note"]):
            hook_module.subprocess.run(["git", "-C", str(main_repo), *args], check=True, capture_output=True)
        (wt / "note.md").write_text("unsaved work\n")
        assert _run_target_hook(monkeypatch, f"git -C {wt} {operation}", main_repo, str(main_repo)) == 2

    @pytest.mark.parametrize("dirty, expected", [("", 0), ("wt", 2)])
    def test_cd_to_missing_directory_noted(self, monkeypatch, capsys, tmp_path, dirty, expected):
        main_repo, wt = _checkout_pair(tmp_path, dirty=dirty)
        command = f"cd {tmp_path / 'nope'}; git reset --hard"
        assert _run_target_hook(monkeypatch, command, main_repo, str(wt)) == expected
        err = capsys.readouterr().err
        assert _checked_line(wt) in err and "判不出命令的目標目錄" in err

    def test_unparseable_without_wipe_word_follows_state(self, monkeypatch, tmp_path):
        main_repo, wt = _checkout_pair(tmp_path, dirty="main")
        assert _run_target_hook(monkeypatch, "git log 'unclosed", main_repo, str(wt)) == 0


# ============================================================================
# 放行的獨立 repo 附提醒、stash create 放行、擋下理由寫被檢查的 checkout
# ============================================================================


def _additional_context(capsys) -> str:
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""


class TestIndependentRepoReminderAndWording:
    _FORMS = ["git -C {other} reset --hard", "(cd {other} && git reset --hard)", "cd {other} && git clean -fd"]

    @pytest.mark.parametrize("template", _FORMS)
    def test_clean_independent_repo_silent(self, monkeypatch, capsys, two_repos, template):
        main_repo, other = two_repos
        assert _run_target_hook(monkeypatch, template.format(other=other), main_repo, str(main_repo)) == 0
        assert _additional_context(capsys) == ""

    @pytest.mark.parametrize("template", _FORMS)
    @pytest.mark.parametrize("change", ["modified", "untracked", "unreadable"])
    def test_dirty_independent_repo_reminded(self, monkeypatch, capsys, two_repos, change, template):
        """有修改、有未追蹤檔，或狀態讀不到：放行並提醒。"""
        main_repo, other = two_repos
        path = {"modified": "f.txt", "untracked": "new.txt", "unreadable": ".git/index"}[change]
        (other / path).write_text("work\n")
        assert _run_target_hook(monkeypatch, template.format(other=other), main_repo, str(main_repo)) == 0
        assert str(other) in _additional_context(capsys)

    @pytest.mark.parametrize("command, expected", [
        ("git stash create", 0),
        ("after=$(git -C $W stash create)", 0),
        ("git stash create; git reset --hard", 2),
        ("git stash create; find . -exec git stash \\;", 2),
        ("git stash", 2),
    ])
    def test_stash_create_allowed(self, monkeypatch, two_repos, command, expected):
        main_repo, _ = two_repos
        assert _run_target_hook(monkeypatch, command, main_repo, str(main_repo)) == expected

    @pytest.mark.parametrize("target, label", [("wt", "被檢查的 checkout"), ("main", "主 repo")])
    def test_denial_names_checked_checkout(self, monkeypatch, capsys, tmp_path, target, label):
        main_repo, wt = _checkout_pair(tmp_path, dirty=target)
        root = {"main": main_repo, "wt": wt}[target]
        assert _run_target_hook(monkeypatch, f"git -C {root} reset --hard", main_repo, str(main_repo)) == 2
        err = capsys.readouterr().err
        assert _checked_line(root) in err and f"{label} 有未提交變更" in err
        assert ("主 repo" in err) == (target == "main")

    def test_warning_names_checked_checkout(self, monkeypatch, capsys, tmp_path):
        """自己的 worktree 乾淨、主 checkout 有未提交變更：放行提醒不宣稱主 repo 乾淨。"""
        main_repo, wt = _checkout_pair(tmp_path, dirty="main")
        assert _run_target_hook(monkeypatch, "git reset --hard", main_repo, str(wt)) == 0
        err = capsys.readouterr().err
        assert "被檢查的 checkout 無未提交變更" in err and "主 repo 無未提交變更" not in err

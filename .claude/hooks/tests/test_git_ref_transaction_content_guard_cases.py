"""
Test: git-ref-transaction-content-guard.py 的其餘輸入案例。

自 test_git_ref_transaction_content_guard.py 搬出（斷言未改），原因：
hooks-test-gate 只對被改動 hook 本體執行名稱完全符合的單一測試檔，原檔耗時
遠超單檔上限。本檔不被 gate 選中，但子集測試與全套件照跑。

gate 驗什麼（留在原檔）：各類別的代表案例（該擋與該放的對照）與不啟動
git 寫入流程的低成本案例。
本檔驗什麼：同類別的其餘輸入，含經真實 update-ref 與 git 命令觸發 hook 的路徑。
剩餘風險：改守衛時，本檔案例的問題要等子集或全套件測試才會被發現。

共用 fixture 與輔助函式自原檔匯入，不複製。原檔的測試類別一律經 base 模組
取用，避免以類別名稱匯入造成重複收集。
"""

import subprocess

import pytest

from . import test_git_ref_transaction_content_guard as base
from .test_git_ref_transaction_content_guard import (  # noqa: F401  (fixture 須在本模組命名空間)
    _DOMAIN_BAD,
    _DOMAIN_OK,
    _DOMAIN_TAG,
    _BAD_IMPORT,
    _ENTITY,
    _EVT_NO_CONSUMER,
    _EVT_PATH,
    _FEATURE,
    _GLYPH_TAG,
    _NOTE,
    _NOTE_OK,
    _NOTE_SWAPPED,
    _SETTINGS,
    _SETTINGS_BAD,
    _SETTINGS_OK,
    _SETTINGS_TAG,
    _SKIP,
    _ZERO_OID,
    _baseline_template,
    _capture,
    _commit_on_main,
    _make_commit_from_files,
    _make_dangling_commit,
    _prepare_merge_commit,
    _run_git,
    _run_guard,
    hook_module,
    scratch_repo,
)


class TestMainIntegration:
    """ref 種類與 WARN 級發現的其餘輸入。"""

    def test_non_heads_ref_is_skipped(self, scratch_repo):
        head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        new_sha = _make_dangling_commit(
            scratch_repo,
            head,
            ".claude/references/z.md",
            "引用 W9-503 的分析結論。\n",
        )
        stdin_text = f"{head} {new_sha} refs/tags/v1\n"

        result = _run_guard(scratch_repo, "prepared", stdin_text)

        assert result.returncode == 0

    def test_deletion_new_oid_zero_is_skipped(self, scratch_repo):
        head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        stdin_text = f"{head} {_ZERO_OID} refs/heads/main\n"

        result = _run_guard(scratch_repo, "prepared", stdin_text)

        assert result.returncode == 0

    def test_new_branch_pointing_to_existing_commit_not_rescanned(self, scratch_repo):
        """模擬 `git checkout -b feature <既有 commit>`：old-oid 全零
        （建立語意），new-oid 是已被 `refs/heads/main` 涵蓋的既有 commit
        ——即使該 commit 內容原本含違規，因非本次 transaction 引入的新
        內容，不應重新掃描。"""
        target = scratch_repo / ".claude" / "references" / "w.md"
        target.parent.mkdir(parents=True)
        target.write_text("引用 W9-504 的分析結論。\n", encoding="utf-8")
        _run_git(["add", "."], cwd=scratch_repo)
        _run_git(["commit", "-q", "-m", "already committed with content"], cwd=scratch_repo)
        head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)

        stdin_text = f"{_ZERO_OID} {head} refs/heads/feature\n"
        result = _run_guard(scratch_repo, "prepared", stdin_text)

        assert result.returncode == 0

    def test_warn_only_finding_allows_with_stderr_message(self, scratch_repo):
        head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        new_sha = _make_dangling_commit(
            scratch_repo,
            head,
            ".claude/references/clean.md",
            "一般內容，無違規，僅屬 framework 路徑會觸發 WARN 提醒。\n",
        )
        stdin_text = f"{head} {new_sha} refs/heads/main\n"

        result = _run_guard(scratch_repo, "prepared", stdin_text)

        assert result.returncode == 0
        assert "framework-rule-edit-skill-trigger" in result.stderr

    def test_same_skill_dir_multi_files_single_warn_with_count(self, scratch_repo):
        """3.3.0-W1-048：同一 skill 目錄多檔變更只出一則 skill-trigger 提醒並附檔數。"""
        head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        for i in range(3):
            target = scratch_repo / f".claude/skills/demo-skill/references/r{i}.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"內容 {i}\n", encoding="utf-8")
        _run_git(["add", "."], cwd=scratch_repo)
        tree = _capture(["write-tree"], cwd=scratch_repo)
        new_sha = _capture(["commit-tree", tree, "-p", head, "-m", "multi"], cwd=scratch_repo)
        _run_git(["reset", "-q", "--hard", head], cwd=scratch_repo)

        result = _run_guard(scratch_repo, "prepared", f"{head} {new_sha} refs/heads/main\n")

        assert result.returncode == 0
        assert result.stderr.count("[skill-trigger]") == 1, result.stderr
        assert ".claude/skills/demo-skill/ 下 3 個檔案" in result.stderr


class TestMergeExemption:
    """合併 commit 豁免的其餘輸入。"""

    def test_merge_with_other_guard_violation_includes_residue_cleanup_note(
        self, scratch_repo
    ):
        """merge 情境下若其他 guard（非 branch-verify）仍 deny，stderr 須含
        MERGE_HEAD 殘局提醒與 `git merge --abort` 清理指引（acceptance 第 2
        條：即使仍被擋，也不留下無提示的殘局）。"""
        main_head, merge_sha = _prepare_merge_commit(
            scratch_repo,
            ".claude/references/merge-note.md",
            "既有內容，不含引用。\n引用 W9-777 的分析結論。\n",
        )
        stdin_text = f"{main_head} {merge_sha} refs/heads/main\n"

        result = _run_guard(scratch_repo, "prepared", stdin_text)

        assert result.returncode == 87
        assert "reference-stability-rule8-guard" in result.stderr
        assert "merge 殘局提醒" in result.stderr
        assert "git merge --abort" in result.stderr

    def test_cas_merge_commit_without_merge_head_allows_non_exempt_path(self, scratch_repo):
        """W1-356 對照表第 1 列：merge-tree + commit-tree 產生的雙 parent 合併
        commit 不建立 MERGE_HEAD，含非豁免檔仍應放行（逐 commit 依 parent 數判定）。"""
        main_head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        _run_git(["checkout", "-q", "-b", "feature/x"], cwd=scratch_repo)
        (scratch_repo / "lib").mkdir(exist_ok=True)
        (scratch_repo / "lib" / "app.dart").write_text("void main() {}\n", encoding="utf-8")
        _run_git(["add", "."], cwd=scratch_repo)
        _run_git(["commit", "-q", "-m", "feature work"], cwd=scratch_repo)
        feature_head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        _run_git(["checkout", "-q", "main"], cwd=scratch_repo)
        merge_sha = _make_commit_from_files(
            scratch_repo, main_head, {"lib/app.dart": b"void main() {}\n"},
            extra_parents=(feature_head,),
        )
        assert _run_git(["rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=scratch_repo)[0] != 0

        result = _run_guard(scratch_repo, "prepared", f"{main_head} {merge_sha} refs/heads/main\n")

        assert result.returncode == 0, result.stderr

    def test_single_parent_commit_with_merge_head_still_denied(self, scratch_repo):
        """W1-356 對照表第 3 列（#101）：MERGE_HEAD 存在但新 commit 只有單一
        parent，不得因 MERGE_HEAD 而豁免。"""
        main_head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        _run_git(["checkout", "-q", "-b", "feature/x"], cwd=scratch_repo)
        (scratch_repo / "other.txt").write_text("x\n", encoding="utf-8")
        _run_git(["add", "."], cwd=scratch_repo)
        _run_git(["commit", "-q", "-m", "feature work"], cwd=scratch_repo)
        _run_git(["checkout", "-q", "main"], cwd=scratch_repo)
        rc, _o, err = _run_git(["merge", "--no-ff", "--no-commit", "feature/x"], cwd=scratch_repo)
        assert rc == 0, err
        assert _run_git(["rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=scratch_repo)[0] == 0
        (scratch_repo / "lib").mkdir(exist_ok=True)
        (scratch_repo / "lib" / "app.dart").write_text("void main() {}\n", encoding="utf-8")
        _run_git(["add", "lib/app.dart"], cwd=scratch_repo)
        tree = _capture(["write-tree"], cwd=scratch_repo)
        single = _capture(["commit-tree", tree, "-p", main_head, "-m", "single"], cwd=scratch_repo)

        result = _run_guard(scratch_repo, "prepared", f"{main_head} {single} refs/heads/main\n")

        assert result.returncode == 87
        assert "branch-verify" in result.stderr

    def test_commit_on_feature_branch_unaffected(self, scratch_repo):
        """worktree／feature 分支內提交行為不變：目標 ref 非保護分支時，
        merge 與直接提交皆不受 branch-verify 管轄（is_merge_commit 旗標
        對此路徑無作用，維持既有放行行為）。"""
        main_head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        _run_git(["checkout", "-q", "-b", "feature/base"], cwd=scratch_repo)
        (scratch_repo / "lib").mkdir(exist_ok=True)
        (scratch_repo / "lib" / "app.dart").write_text("void main() {}\n", encoding="utf-8")
        _run_git(["add", "."], cwd=scratch_repo)
        _run_git(["commit", "-q", "-m", "feature base"], cwd=scratch_repo)
        feature_head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)

        stdin_text = f"{main_head} {feature_head} refs/heads/feature/base\n"
        result = _run_guard(scratch_repo, "prepared", stdin_text)

        assert result.returncode == 0, result.stderr


class TestWorktreeBranchResolution:
    """經真實 update-ref 觸發 hook 的分支判定。"""

    _ENV_BASE = base.TestWorktreeBranchResolution._ENV_BASE
    wt_repo = base.TestWorktreeBranchResolution.__dict__["wt_repo"]
    _dangling = base.TestWorktreeBranchResolution._dangling
    _update_ref = base.TestWorktreeBranchResolution._update_ref

    def test_b_protected_branch_write_denied_when_env_points_to_feature_worktree(self, wt_repo):
        main, wt = wt_repo
        new_sha = self._dangling(main, "src/violation.txt")
        result = self._update_ref(main, ["refs/heads/main", new_sha], project_dir=wt)
        assert result.returncode != 0, result.stderr
        assert "branch-verify" in result.stderr

    def test_ref_decides_branch_not_worktree_head(self, wt_repo):
        """寫入的 ref 為 refs/heads/main，即使 cwd 在 feature worktree（HEAD=feat/x）也應判為保護分支。"""
        main, wt = wt_repo
        new_sha = self._dangling(wt, "src/violation.txt")
        result = self._update_ref(wt, ["refs/heads/main", new_sha], project_dir=wt)
        assert result.returncode != 0, result.stderr

    def test_detached_head_write_keeps_head_based_verdict(self, wt_repo):
        """detached HEAD 寫入（ref 為 HEAD，不帶分支名）：維持讀該 worktree HEAD 的現行判定，
        detached 無分支名 -> 不檢查；env 指向 main checkout 不得改變結論。"""
        main, wt = wt_repo
        _capture(["checkout", "-q", "--detach"], cwd=wt)
        new_sha = self._dangling(wt, "src/detached.txt")
        result = self._update_ref(wt, ["--no-deref", "HEAD", new_sha], project_dir=main)
        assert result.returncode == 0, result.stderr


class TestPrevalidateOnlyMode:
    """預驗證 token 的其餘輸入。"""

    _run = base.TestPrevalidateOnlyMode._run

    def test_clean_emits_token_only_in_prevalidate_mode(self, scratch_repo):
        _capture(["checkout", "-q", "-b", "feat/z"], cwd=scratch_repo)
        head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        new = _make_dangling_commit(scratch_repo, head, "docs/clean.md", "乾淨\n")
        on = self._run(scratch_repo, "refs/heads/feat/z", new, head, True)
        off = self._run(scratch_repo, "refs/heads/feat/z", new, head, False)
        assert on.returncode == 0 and on.stdout.strip() == "PREVALIDATE_CLEAN", on.stderr
        assert off.returncode == 0 and off.stdout == ""

    def test_deny_never_emits_token(self, scratch_repo):
        head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        new = _make_dangling_commit(scratch_repo, head, "src/violation.txt", "違規\n")
        r = self._run(scratch_repo, "refs/heads/main", new, head, True)
        assert r.returncode == hook_module.EXIT_BLOCK
        assert "PREVALIDATE_CLEAN" not in r.stdout


class TestDocValidateOnRefTransaction:
    """doc validate 的工作區不一致情境。"""

    _commit_keep_worktree = staticmethod(
        base.TestDocValidateOnRefTransaction._commit_keep_worktree)

    def test_worktree_differs_from_commit_tree_downgrades_to_warn(self, scratch_repo):
        stdin_text = self._commit_keep_worktree(scratch_repo, _EVT_NO_CONSUMER)
        (scratch_repo / _EVT_PATH).write_text(_EVT_NO_CONSUMER + "未提交的修改。\n", encoding="utf-8")
        result = _run_guard(scratch_repo, "prepared", stdin_text)
        assert result.returncode == 0
        assert "[doc-validate]" in result.stderr
        assert "不一致" in result.stderr


class TestSettingsJsonSyntax:
    """settings.json 語法檢查的其餘輸入。"""

    _install_shim = staticmethod(base.TestSettingsJsonSyntax._install_shim)
    _guard = staticmethod(base.TestSettingsJsonSyntax._guard)

    def test_invalid_json_aborts_update_ref(self, scratch_repo):
        head = _commit_on_main(scratch_repo, {_SETTINGS: _SETTINGS_OK})
        bad = _make_commit_from_files(scratch_repo, head, {_SETTINGS: _SETTINGS_BAD})
        self._install_shim(scratch_repo)

        rc, _out, err = _run_git(["update-ref", "refs/heads/main", bad, head], cwd=scratch_repo)

        assert rc != 0
        assert _capture(["rev-parse", "main"], cwd=scratch_repo) == head
        assert _SETTINGS_TAG in err and "第 3 行第 1 列" in err
        assert "重送一次" not in err  # 語法錯誤重送無效，提示只給讀到空內容者

    def test_valid_json_passes_update_ref(self, scratch_repo):
        head = _commit_on_main(scratch_repo, {_SETTINGS: _SETTINGS_OK})
        new = _make_commit_from_files(scratch_repo, head, {_SETTINGS: b'{"hooks": {"x": 1}}\n'})
        self._install_shim(scratch_repo)

        rc, _out, err = _run_git(["update-ref", "refs/heads/main", new, head], cwd=scratch_repo)

        assert rc == 0, err
        assert _capture(["rev-parse", "main"], cwd=scratch_repo) == new
        assert _SETTINGS_TAG not in err

    def test_empty_file_denied_but_deletion_allowed(self, scratch_repo):
        head = _commit_on_main(scratch_repo, {_SETTINGS: _SETTINGS_OK})
        empty = _make_commit_from_files(scratch_repo, head, {_SETTINGS: b""})
        deleted = _make_commit_from_files(scratch_repo, head, {_SETTINGS: None})

        denied = self._guard(scratch_repo, head, empty)
        allowed = self._guard(scratch_repo, head, deleted)

        assert denied.returncode == 87 and _SETTINGS_TAG in denied.stderr
        assert "讀到的內容是空的" in denied.stderr and "重送一次" in denied.stderr
        assert allowed.returncode == 0 and _SETTINGS_TAG not in allowed.stderr

    def test_existing_broken_file_untouched_by_commit_allowed(self, scratch_repo):
        head = _commit_on_main(scratch_repo, {_SETTINGS: _SETTINGS_BAD})
        other = _make_commit_from_files(scratch_repo, head, {".claude/notes/a.md": b"a\n"})

        assert self._guard(scratch_repo, head, other).returncode == 0

    def test_merge_commit_bringing_invalid_json_denied(self, scratch_repo):
        main_head, merge_sha = _prepare_merge_commit(
            scratch_repo, _SETTINGS, _SETTINGS_BAD.decode())

        result = self._guard(scratch_repo, main_head, merge_sha)

        assert result.returncode == 87
        assert _SETTINGS_TAG in result.stderr

    @pytest.mark.parametrize("builder", ["batched", "legacy"])
    def test_both_builders_mark_deleted(self, scratch_repo, monkeypatch, builder):
        head = _commit_on_main(
            scratch_repo, {_SETTINGS: _SETTINGS_OK, ".claude/notes/a.md": b"a\n"})
        new = _make_commit_from_files(
            scratch_repo, head, {_SETTINGS: None, ".claude/notes/a.md": b""})
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)

        if builder == "legacy":
            files = hook_module._build_scan_files_legacy(new, scratch_repo)
        else:
            files = hook_module._build_scan_files_batched({new: head}, scratch_repo)[new]

        assert {f.rel_path: (f.post_text, f.deleted) for f in files} == {
            _SETTINGS: ("", True), ".claude/notes/a.md": ("", False)}


class TestHomoglyph:
    """形似字檢查經真實 git 寫入路徑的輸入。"""

    _install_shim = staticmethod(base.TestSettingsJsonSyntax._install_shim)
    _guard = staticmethod(base.TestSettingsJsonSyntax._guard)

    def test_swap_aborts_update_ref_with_way_out(self, scratch_repo):
        head = _commit_on_main(scratch_repo, {_NOTE: _NOTE_OK})
        bad = _make_commit_from_files(scratch_repo, head, {_NOTE: _NOTE_SWAPPED})
        self._install_shim(scratch_repo)

        rc, _out, err = _run_git(["update-ref", "refs/heads/main", bad, head], cwd=scratch_repo)

        assert rc != 0
        assert _capture(["rev-parse", "main"], cwd=scratch_repo) == head
        assert _GLYPH_TAG in err and _NOTE in err and "這是汲染的說明" in err
        assert _SKIP in err and "commit msg" in err

    @pytest.mark.parametrize("before,after,message", [
        (_NOTE_OK, _NOTE_OK + "向河川汲取\n".encode(), "add"),
        (_NOTE_OK, _NOTE_SWAPPED, f"swap {_SKIP}"),
        (_NOTE_OK, b"", "empty"),
        (_NOTE_OK, None, "delete"),
        (None, _NOTE_SWAPPED, "new file"),
        # 同檔兩處相隔的改動分屬不同 hunk，不算替換
        ("汙\na\nb\n舊\n".encode(), "a\nb\n汲取\n".encode(), "separate hunks"),
    ], ids=["added-only", "marker", "emptied", "deleted", "new-file", "separate-hunks"])
    def test_allowed_inputs(self, scratch_repo, before, after, message):
        head = _commit_on_main(scratch_repo, {_NOTE: before} if before else {".claude/notes/b.md": b"b\n"})
        new = _make_commit_from_files(scratch_repo, head, {_NOTE: after}, message=message)

        result = self._guard(scratch_repo, head, new)

        assert result.returncode == 0, result.stderr
        assert _GLYPH_TAG not in result.stderr

    @pytest.mark.parametrize("branch_message", [f"swap {_SKIP}", "swap"])
    def test_merge_commit_exempt(self, scratch_repo, branch_message):
        """分支已提交的替換經 commit-tree 加 update-ref 合併；合併訊息沒有標記。"""
        head = _commit_on_main(scratch_repo, {_NOTE: _NOTE_OK})
        feature = _make_commit_from_files(
            scratch_repo, head, {_NOTE: _NOTE_SWAPPED}, message=branch_message)
        _capture(["update-ref", "refs/heads/feature/x", feature], cwd=scratch_repo)
        merge = _make_commit_from_files(
            scratch_repo, head, {_NOTE: _NOTE_SWAPPED}, extra_parents=(feature,), message="Merge")
        self._install_shim(scratch_repo)

        rc, _out, err = _run_git(["update-ref", "refs/heads/main", merge, head], cwd=scratch_repo)

        assert rc == 0, err
        assert _capture(["rev-parse", "main"], cwd=scratch_repo) == merge

    def _rebase(self, repo, message):
        self._side_branch(repo, message)
        return "side", [["checkout", "-q", "side"], ["rebase", "-q", "main"]]

    def _cherry_pick(self, repo, message):
        self._side_branch(repo, message)
        return "main", [["cherry-pick", "side"]]

    @staticmethod
    def _side_branch(repo, message):
        """side 帶一個替換 commit，main 另外前進一個 commit。"""
        head = _commit_on_main(repo, {_NOTE: _NOTE_OK})
        side = _make_commit_from_files(repo, head, {_NOTE: _NOTE_SWAPPED}, message=message)
        _capture(["branch", "side", side], cwd=repo)
        _commit_on_main(repo, {".claude/notes/b.md": b"b\n"})

    @staticmethod
    def _revert(repo, message):
        """還原一筆把汲改回汙的修正；帶標記時依指引改用 --no-commit 後自行提交。"""
        _commit_on_main(repo, {_NOTE: _NOTE_SWAPPED})
        _commit_on_main(repo, {_NOTE: _NOTE_OK})
        if _SKIP not in message:
            return "main", [["revert", "--no-edit", "HEAD"]]
        return "main", [["revert", "--no-commit", "HEAD"], ["commit", "-q", "-m", message]]

    @staticmethod
    def _amend(repo, message):
        _commit_on_main(repo, {_NOTE: _NOTE_OK})
        _commit_on_main(repo, {".claude/notes/b.md": b"b\n"})
        (repo / _NOTE).write_bytes(_NOTE_SWAPPED)
        return "main", [["add", _NOTE], ["commit", "-q", "--amend", "-m", message]]

    @pytest.mark.parametrize("marked", [False, True], ids=["hit", "marker"])
    @pytest.mark.parametrize("path", ["rebase", "cherry_pick", "revert", "amend"])
    def test_single_parent_paths(self, scratch_repo, path, marked):
        branch, commands = getattr(self, f"_{path}")(
            scratch_repo, f"swap {_SKIP}" if marked else "swap")
        before = _capture(["rev-parse", branch], cwd=scratch_repo)
        self._install_shim(scratch_repo)

        for args in commands[:-1]:
            _capture(args, cwd=scratch_repo)
        rc, _out, err = _run_git(commands[-1], cwd=scratch_repo)

        after = _capture(["rev-parse", branch], cwd=scratch_repo)
        if marked:
            assert rc == 0 and after != before, err
            assert _GLYPH_TAG not in err
        else:
            assert rc != 0 and after == before
            assert _GLYPH_TAG in err

    def test_unreadable_message_skips_only_this_check(self, scratch_repo):
        """訊息不是 UTF-8 時略過本檢查並寫 stderr；同一提交的其他檢查照樣阻擋。"""
        head = _commit_on_main(scratch_repo, {_NOTE: _NOTE_OK, _SETTINGS: _SETTINGS_OK})
        source = _make_commit_from_files(
            scratch_repo, head, {_NOTE: _NOTE_SWAPPED, _SETTINGS: _SETTINGS_BAD})
        raw = subprocess.run(["git", "cat-file", "commit", source], cwd=str(scratch_repo),
                             capture_output=True, check=True).stdout
        bad = subprocess.run(
            ["git", "hash-object", "-t", "commit", "-w", "--stdin"], cwd=str(scratch_repo),
            input=raw.replace(b"multi", b"\xff\xfe"), capture_output=True, check=True,
        ).stdout.decode().strip()

        result = self._guard(scratch_repo, head, bad)

        assert "形似字檢查略過" in result.stderr and _GLYPH_TAG not in result.stderr
        assert result.returncode == 87 and _SETTINGS_TAG in result.stderr


class TestDomainImport:
    """domain import 提醒經守衛子程序的輸入。"""

    _guard = staticmethod(base.TestDomainImport._guard)

    def test_new_import_warns_without_blocking(self, scratch_repo, monkeypatch):
        """CLAUDE_PROJECT_DIR 未設定時同樣判定。"""
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
        head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        new = _make_commit_from_files(scratch_repo, head, {_ENTITY: _DOMAIN_BAD})
        TestSettingsJsonSyntax._install_shim(scratch_repo)

        rc, _out, err = _run_git(["update-ref", _FEATURE, new], cwd=scratch_repo)

        assert rc == 0, err
        assert _capture(["rev-parse", _FEATURE], cwd=scratch_repo) == new
        assert _DOMAIN_TAG in err and _ENTITY in err and _BAD_IMPORT in err

    @pytest.mark.parametrize("before,after", [
        ({}, {"lib/presentation/page.dart": _DOMAIN_BAD}),
        ({}, {_ENTITY: _DOMAIN_OK}),
        ({_ENTITY: _DOMAIN_BAD}, {_ENTITY: _DOMAIN_BAD + b"class Other {}\n"}),
        ({_ENTITY: _DOMAIN_BAD}, {_ENTITY: b""}),
        ({_ENTITY: _DOMAIN_BAD}, {_ENTITY: None}),
        ({}, {"lib/domain/notes.md": _DOMAIN_BAD}),
        ({}, {_ENTITY: f"// {_BAD_IMPORT}\n".encode()}),
    ], ids=["no-domain-dir", "allowed-import", "existing-line", "emptied", "deleted",
            "not-dart", "comment"])
    def test_no_warning(self, scratch_repo, before, after):
        head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        if before:
            head = _commit_on_main(scratch_repo, before)
        new = _make_commit_from_files(scratch_repo, head, after)

        result = self._guard(scratch_repo, head, new)

        assert result.returncode == 0, result.stderr
        assert _DOMAIN_TAG not in result.stderr

    def test_merge_commit_not_exempt(self, scratch_repo):
        """分支已在 ref 上，本次只有合併 commit 是新的；以第一親代差異判定。"""
        head = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        feature = _make_commit_from_files(scratch_repo, head, {_ENTITY: _DOMAIN_BAD})
        _capture(["update-ref", _FEATURE, feature], cwd=scratch_repo)
        merge = _make_commit_from_files(
            scratch_repo, head, {_ENTITY: _DOMAIN_BAD}, extra_parents=(feature,))

        result = _run_guard(scratch_repo, "prepared", f"{head} {merge} refs/heads/main\n")

        assert result.returncode == 0, result.stderr
        assert _DOMAIN_TAG in result.stderr


class TestBinaryContentSkip:
    """二進位與非 UTF-8 內容的其餘輸入。"""

    _INFO = base.TestBinaryContentSkip._INFO
    _PNG = base.TestBinaryContentSkip._PNG
    _VIOLATION = base.TestBinaryContentSkip._VIOLATION
    _guard = base.TestBinaryContentSkip._guard

    def test_binary_with_violating_text_reports_skip_and_still_blocks(self, scratch_repo):
        result = self._guard(scratch_repo, {
            "img.png": self._PNG, ".claude/references/y.md": self._VIOLATION})
        assert result.returncode == 87
        assert self._INFO + "img.png" in result.stderr
        assert "reference-stability-rule8-guard" in result.stderr

    def test_binary_only_allows(self, scratch_repo):
        # 路徑用 .claude/notes/（保護分支豁免前綴），避免 branch-verify 介入
        result = self._guard(scratch_repo, {".claude/notes/img.png": self._PNG})
        assert result.returncode == 0, result.stderr
        assert self._INFO + ".claude/notes/img.png" in result.stderr

    @pytest.mark.parametrize("read,empty", [
        (lambda repo, old, new: hook_module._git_show(f"{new}:img.png", repo), ""),
        (lambda repo, old, new: hook_module._added_text(old, new, "img.png", repo), ""),
        (lambda repo, old, new: hook_module._cat_file_batch([f"{new}:img.png"], repo), [""]),
    ], ids=["_git_show", "_added_text", "_cat_file_batch"])
    def test_each_reader_reports_skip_once(self, scratch_repo, capsys, read, empty):
        """逐一直接呼叫：整體執行時同一檔會由多條路徑印出，分不出哪個呼叫點漏印。"""
        old = _capture(["rev-parse", "HEAD"], cwd=scratch_repo)
        new = _make_commit_from_files(scratch_repo, old, {"img.png": self._PNG})
        assert read(scratch_repo, old, new) == empty
        assert capsys.readouterr().err == self._INFO + "img.png\n"

    def test_non_utf8_settings_json_still_blocked(self, scratch_repo):
        result = self._guard(scratch_repo, {".claude/settings.json": b'{"k": "\xff\xfe"}\n'})
        assert result.returncode == 87
        assert "settings-json-syntax" in result.stderr

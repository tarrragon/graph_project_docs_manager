"""ticket track commit 子命令測試套件。

驗證：
1. 命令可在 where.files 子集內提交並印出 SHA。
2. 超出宣告範圍的檔案被拒絕（不部分提交）。
3. where.files 未宣告任何寫入路徑時拒絕提交；ANA 型觸發時訊息含 ANA 預設
   唯讀說明與 ::write 標註方式，非 ANA 型訊息不含該段（0.1.0-W3-034）。
4. ticket 不存在時回傳錯誤。
5. 空 tree 短路視為成功（無需提交）。
6. 提交失敗時印出錯誤並回傳非零。
7. 目錄型 where.files 宣告：傳個別檔名可成功提交（0.2.1-W3-1090）。
8. 目錄型 where.files 宣告：傳目錄本身會展開為實際變更檔案後提交，
   commit_files_isolated 恆收到具體檔案清單而非目錄字面值（0.2.1-W3-1090）。
9. --worktree 未指定時沿用 resolve_project_cwd()（既有行為不變）。
10. --worktree 指定且為合法 git 目錄時，repo root 改以該目錄為準
    （0.2.1-W4-017）。
11. --worktree 指定但非合法 git 目錄時拒絕提交並印出錯誤（0.2.1-W4-017）。
12. linked worktree 端到端場景：新檔可 add、已修改檔不再誤判空 tree，
    commit 落在 worktree 分支，主 repo 共用 index 未被觸碰
    （0.2.1-W4-017）。
"""
import argparse
import importlib.util
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from ticket_system.commands import track_commit


_TICKET_ID = "0.2.1-W3-999"
_VERSION = "0.2.1"


def _ticket(files):
    return {"id": _TICKET_ID, "type": "IMP", "where": {"files": files}}


def _args(files, message="test commit", worktree=None):
    return argparse.Namespace(
        ticket_id=_TICKET_ID, message=message, files=files, worktree=worktree
    )


class TestExecuteCommit:
    def test_commits_files_within_declared_scope(self, capsys):
        declared = ["a/b.py", "a/c.py"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "committed", "commit_sha": "abc123", "error": None},
             ) as mock_commit:
            rc = track_commit.execute_commit(_args(["a/b.py"]), _VERSION)

        assert rc == 0
        mock_commit.assert_called_once()
        called_paths, called_message = mock_commit.call_args[0]
        assert called_paths == ["a/b.py"]
        assert called_message == "test commit"
        out = capsys.readouterr().out
        assert "abc123" in out

    def test_rejects_files_outside_declared_scope(self, capsys):
        declared = ["a/b.py"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch.object(track_commit, "commit_files_isolated") as mock_commit:
            rc = track_commit.execute_commit(_args(["a/other.py"]), _VERSION)

        assert rc == 1
        mock_commit.assert_not_called()
        err_or_out = capsys.readouterr().out
        assert "a/other.py" in err_or_out

    def test_rejects_partial_subset_when_any_file_out_of_scope(self, capsys):
        """混合宣告內/宣告外檔案時整批拒絕，不部分提交。"""
        declared = ["a/b.py"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch.object(track_commit, "commit_files_isolated") as mock_commit:
            rc = track_commit.execute_commit(_args(["a/b.py", "a/other.py"]), _VERSION)

        assert rc == 1
        mock_commit.assert_not_called()

    def test_rejects_when_where_files_declares_no_write_paths(self, capsys):
        with patch.object(track_commit, "load_ticket", return_value=_ticket([])), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch.object(track_commit, "commit_files_isolated") as mock_commit:
            rc = track_commit.execute_commit(_args(["a/b.py"]), _VERSION)

        assert rc == 1
        mock_commit.assert_not_called()
        # 非 ANA 型（預設 IMP）觸發時，訊息不含 ANA 預設唯讀說明（0.1.0-W3-034）。
        assert "ANA 型" not in capsys.readouterr().out

    def test_rejects_when_ana_ticket_declares_only_read_paths(self, capsys):
        """ANA 型 where.files 逐檔未標 ::write 時 write_files() 恆空，訊息須
        說明 ANA 預設唯讀與 ::write 標註方式，避免誤判為 CLI bug（0.1.0-W3-034）。"""
        ticket = {"id": _TICKET_ID, "type": "ANA", "where": {"files": ["a/b.py"]}}
        with patch.object(track_commit, "load_ticket", return_value=ticket), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch.object(track_commit, "commit_files_isolated") as mock_commit:
            rc = track_commit.execute_commit(_args(["a/b.py"]), _VERSION)

        assert rc == 1
        mock_commit.assert_not_called()
        out = capsys.readouterr().out
        assert "ANA 型" in out
        assert "::write" in out

    def test_ana_ticket_can_commit_own_md_without_write_declaration(self):
        """E2：ANA 票 where.files 全唯讀，僅提交票自身 md 應放行。"""
        ticket = {"id": _TICKET_ID, "type": "ANA", "where": {"files": ["a/b.py"]}}
        own = "/repo/docs/work-logs/t/" + _TICKET_ID + ".md"
        with patch.object(track_commit, "load_ticket", return_value=ticket), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch.object(track_commit, "get_ticket_path", return_value=own), \
             patch.object(
                 track_commit, "commit_files_isolated",
                 return_value={"status": "committed", "commit_sha": "abc123"},
             ) as mock_commit:
            rc = track_commit.execute_commit(_args([own]), _VERSION)

        assert rc == 0
        mock_commit.assert_called_once()

    def test_ana_ticket_own_md_plus_foreign_path_still_rejected(self):
        """E2 正向對照：票自身 md 搭配非票面路徑仍整批拒絕。"""
        ticket = {"id": _TICKET_ID, "type": "ANA", "where": {"files": ["a/b.py"]}}
        own = "/repo/docs/work-logs/t/" + _TICKET_ID + ".md"
        with patch.object(track_commit, "load_ticket", return_value=ticket), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch.object(track_commit, "get_ticket_path", return_value=own), \
             patch.object(track_commit, "commit_files_isolated") as mock_commit:
            rc = track_commit.execute_commit(_args([own, "a/b.py"]), _VERSION)

        assert rc == 1
        mock_commit.assert_not_called()

    def test_missing_ticket_returns_error(self, capsys):
        with patch.object(track_commit, "load_ticket", return_value=None):
            rc = track_commit.execute_commit(_args(["a/b.py"]), _VERSION)

        assert rc == 1

    def test_empty_status_treated_as_success(self, capsys):
        declared = ["a/b.py"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "empty", "commit_sha": None, "error": None},
             ):
            rc = track_commit.execute_commit(_args(["a/b.py"]), _VERSION)

        assert rc == 0

    def test_failed_status_prints_error_and_returns_nonzero(self, capsys):
        declared = ["a/b.py"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "failed", "commit_sha": None, "error": "提交範圍自我驗證失敗"},
             ):
            rc = track_commit.execute_commit(_args(["a/b.py"]), _VERSION)

        assert rc == 1
        out = capsys.readouterr().out
        assert "提交範圍自我驗證失敗" in out


class TestExecuteCommitRetry:
    """track commit 遇 CAS 拒絕在命令內重試（3.10.0-W1-007）。"""

    _CAS = {
        "status": "failed", "commit_sha": None, "failure_kind": "cas",
        "error": "cannot lock ref 'HEAD': is at aaaa but expected bbbb",
    }
    _OK = {"status": "committed", "commit_sha": "abc123", "error": None}
    _REJECTED = {
        "status": "failed", "commit_sha": None, "failure_kind": "hook_rejected",
        "error": "fatal: ref updates aborted by hook",
    }

    def _execute(self, results):
        with patch.object(track_commit, "load_ticket", return_value=_ticket(["a/b.py"])), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("ticket_system.lib.git_utils._sleep", lambda _s: None), \
             patch.object(track_commit, "commit_files_isolated", side_effect=results) as mock_commit:
            rc = track_commit.execute_commit(_args(["a/b.py"]), _VERSION)
        return rc, mock_commit

    def test_one_cas_rejection_then_exit_zero(self, capsys):
        rc, mock_commit = self._execute([dict(self._CAS), dict(self._OK)])
        assert rc == 0
        assert mock_commit.call_count == 2
        assert "abc123" in capsys.readouterr().out

    def test_hook_rejection_tries_once_with_same_message(self, capsys):
        rc, mock_commit = self._execute([dict(self._REJECTED), dict(self._OK)])
        assert rc == 1
        assert mock_commit.call_count == 1
        out = capsys.readouterr().out
        assert "[ERROR] 提交失敗：fatal: ref updates aborted by hook" in out
        assert track_commit.HOOK_REJECTION_GUIDANCE in out


class TestExecuteCommitRetryWorktreeUnchanged:
    """重試前核對工作區未變：提交前檢查只涵蓋首次嘗試當下的內容。"""

    @pytest.fixture
    def repo(self, tmp_path):
        _git(tmp_path, "init", "-q", "-b", "main")
        _git(tmp_path, "config", "user.email", "t@example.com")
        _git(tmp_path, "config", "user.name", "t")
        target = tmp_path / "a" / "b.py"
        target.parent.mkdir()
        target.write_text("v1\n")
        _git(tmp_path, "add", "a/b.py")
        _git(tmp_path, "commit", "-q", "-m", "init")
        target.write_text("v2\n")
        return tmp_path

    def _execute_with_first_cas(self, repo, during_first_attempt):
        real = track_commit.commit_files_isolated
        calls = []

        def flaky(paths, message, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                during_first_attempt()
                return dict(TestExecuteCommitRetry._CAS)
            return real(paths, message, **kwargs)

        with patch.object(track_commit, "load_ticket", return_value=_ticket(["a/b.py"])), \
             patch.object(track_commit, "resolve_project_cwd", return_value=str(repo)), \
             patch("ticket_system.lib.git_utils._sleep", lambda _s: None), \
             patch.object(track_commit, "commit_files_isolated", side_effect=flaky):
            rc = track_commit.execute_commit(_args(["a/b.py"]), _VERSION)
        return rc, len(calls)

    def test_file_changed_between_attempts_stops_without_commit(self, repo, capsys):
        head = _git(repo, "rev-parse", "HEAD").stdout
        rc, calls = self._execute_with_first_cas(
            repo, lambda: (repo / "a" / "b.py").write_text("unchecked\n")
        )
        assert rc != 0
        assert calls == 1
        assert _git(repo, "rev-parse", "HEAD").stdout == head
        out = capsys.readouterr().out
        assert "工作區在重試期間被改" in out
        assert "請重跑本命令" in out

    def test_control_unchanged_content_retries_and_commits(self, repo):
        head = _git(repo, "rev-parse", "HEAD").stdout
        rc, calls = self._execute_with_first_cas(repo, lambda: None)
        assert rc == 0
        assert calls == 2
        assert _git(repo, "rev-parse", "HEAD").stdout != head
        assert _git(repo, "show", "HEAD:a/b.py").stdout == "v2\n"


class TestMessageParts:
    """多個 -m 依 git 慣例以空行合併；任一段為空或僅空白即拒絕。"""

    @staticmethod
    def _run(message):
        with patch.object(track_commit, "load_ticket", return_value=_ticket(["a/b.py"])), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch.object(track_commit, "apply_attribution",
                          side_effect=lambda m, _root: (m, None)), \
             patch.object(
                 track_commit, "commit_files_isolated",
                 return_value={"status": "committed", "commit_sha": "m1", "error": None},
             ) as mock_commit:
            rc = track_commit.execute_commit(_args(["a/b.py"], message=message), _VERSION)
        return rc, mock_commit

    @pytest.mark.parametrize("message, expected", [
        (["第一段", "第二段"], "第一段\n\n第二段"),
        (["只有一段"], "只有一段"),
        ("字串單段", "字串單段"),
        (["[skip homoglyph]", "第二段"], "[skip homoglyph]\n\n第二段"),
    ])
    def test_parts_joined_with_blank_line(self, message, expected):
        rc, mock_commit = self._run(message)
        assert rc == 0
        assert mock_commit.call_args[0][1] == expected

    @pytest.mark.parametrize("message", [
        "", "   ", [""], ["有字", "  "], ["\n", "有字"],
    ])
    def test_blank_part_rejected_without_commit(self, message, capsys):
        rc, mock_commit = self._run(message)
        assert rc == 1
        mock_commit.assert_not_called()
        assert "-m 訊息為空或僅空白，拒絕提交" in capsys.readouterr().out

    @pytest.mark.parametrize("argv_messages, expected", [
        (["-m", "[skip homoglyph]", "-m", "第二段"], "[skip homoglyph]\n\n第二段"),
        (["-m", "一", "--message", "二", "-m", "三"], "一\n\n二\n\n三"),
        (["-m", "單一"], "單一"),
    ])
    def test_parser_collects_every_message(self, argv_messages, expected):
        root = argparse.ArgumentParser()
        track_commit.register_commit_command(root.add_subparsers(dest="cmd"))
        ns = root.parse_args(
            ["commit", _TICKET_ID, *argv_messages, "--", "a/b.py"]
        )
        rc, mock_commit = self._run(ns.message)
        assert rc == 0
        assert mock_commit.call_args[0][1] == expected


class TestBaseDirIndependentFromCwd:
    """0.2.1-W3-932：base_dir 固定用 repo_root，不受 os.getcwd() 影響
    （ticket shim 以 `uv run --directory <skill_dir>` 呼叫，process 實際
    cwd 會被切到 skill_dir，與呼叫者鍵入指令時所在目錄不同）。
    覆蓋三種輸入形式：repo-root 相對路徑、絕對路徑、shim 式 cwd（不在
    repo 根，模擬 os.getcwd() 被切到 skill_dir 的情況）。
    """

    def test_relative_input_resolved_against_repo_root_not_cwd(self, capsys):
        """輸入為 repo-root 相對路徑，即使 os.getcwd() 被切到別處（模擬
        shim 的 --directory 行為）仍應正確比對到宣告範圍內。"""
        declared = ["a/b.py"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo/.claude/skills/ticket"), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "committed", "commit_sha": "def456", "error": None},
             ) as mock_commit:
            rc = track_commit.execute_commit(_args(["a/b.py"]), _VERSION)

        assert rc == 0
        mock_commit.assert_called_once()
        called_paths, _ = mock_commit.call_args[0]
        assert called_paths == ["a/b.py"]

    def test_absolute_input_resolved_correctly_regardless_of_cwd(self, capsys):
        """輸入為絕對路徑時，不受 base_dir 選擇影響，仍應正確比對。"""
        declared = ["a/b.py"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo/.claude/skills/ticket"), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "committed", "commit_sha": "ghi789", "error": None},
             ) as mock_commit:
            rc = track_commit.execute_commit(_args(["/repo/a/b.py"]), _VERSION)

        assert rc == 0
        mock_commit.assert_called_once()
        called_paths, _ = mock_commit.call_args[0]
        assert called_paths == ["a/b.py"]

    def test_shim_style_cwd_outside_repo_root_still_matches_declared_scope(self, capsys):
        """重現 PM 的實際回報場景：shim 的 os.getcwd() 落在 skill_dir
        （repo 根下的子目錄，但非 repo 根本身），輸入為 repo-root 相對
        路徑時應成功比對，不再誤判越界。"""
        declared = [
            ".claude/skills/ticket/ticket_system/tools/dispatch_prompt_baseline.py"
        ]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo/.claude/skills/ticket"), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "committed", "commit_sha": "jkl012", "error": None},
             ) as mock_commit:
            rc = track_commit.execute_commit(
                _args(
                    [
                        ".claude/skills/ticket/ticket_system/tools/"
                        "dispatch_prompt_baseline.py"
                    ]
                ),
                _VERSION,
            )

        assert rc == 0
        mock_commit.assert_called_once()


class TestDirectoryDeclarationScope:
    """0.2.1-W3-1090：目錄型 where.files 宣告下，個別檔名與目錄本身兩種
    呼叫形式皆可成功提交；commit_files_isolated 恆收到具體檔案清單。"""

    def test_individual_file_under_declared_directory_accepted(self, capsys):
        """宣告 `a/dir`（目錄），傳入其下個別檔名應通過範圍檢查並提交。"""
        declared = ["a/dir"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch("os.path.isdir", return_value=False), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "committed", "commit_sha": "aaa111", "error": None},
             ) as mock_commit:
            rc = track_commit.execute_commit(_args(["a/dir/file.py"]), _VERSION)

        assert rc == 0
        mock_commit.assert_called_once()
        called_paths, _ = mock_commit.call_args[0]
        assert called_paths == ["a/dir/file.py"]

    def test_directory_itself_expands_to_concrete_changed_files(self, capsys, tmp_path):
        """宣告 `a/dir`（目錄），傳入目錄本身應展開為 git 回報的實際變更
        檔案後才交給 commit_files_isolated——後者恆收到具體檔案清單，不
        收到目錄字面值，故自我驗證不因目錄展開而誤判。"""
        declared = ["a/dir"]
        status_output = " M a/dir/file1.py\0?? a/dir/file2.py\0"
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch("os.path.isdir", return_value=True), \
             patch.object(track_commit, "get_ticket_state_root", return_value=tmp_path), \
             patch.object(track_commit, "_git_status_porcelain", return_value=status_output), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "committed", "commit_sha": "bbb222", "error": None},
             ) as mock_commit:
            rc = track_commit.execute_commit(_args(["a/dir"]), _VERSION)

        assert rc == 0
        mock_commit.assert_called_once()
        called_paths, _ = mock_commit.call_args[0]
        assert set(called_paths) == {"a/dir/file1.py", "a/dir/file2.py"}
        for p in called_paths:
            assert "a/dir" != p  # 恆為具體檔案，非目錄字面值

    def test_directory_with_no_changed_files_rejected(self, capsys, tmp_path):
        """宣告的目錄下 git status 無任何變更檔案時，無可提交內容，拒絕
        （不將目錄字面值傳給 commit_files_isolated）。"""
        declared = ["a/dir"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch("os.path.isdir", return_value=True), \
             patch.object(track_commit, "get_ticket_state_root", return_value=tmp_path), \
             patch.object(track_commit, "_git_status_porcelain", return_value=""), \
             patch.object(track_commit, "commit_files_isolated") as mock_commit:
            rc = track_commit.execute_commit(_args(["a/dir"]), _VERSION)

        assert rc == 1
        mock_commit.assert_not_called()

    def test_directory_expansion_excludes_other_active_ticket_files(self, capsys, tmp_path):
        """0.2.1-W3-1323（3-B B1）：目錄型宣告展開下，並行環境中另一活躍
        派發（不同 ticket_id）宣告的檔案不應被吸入本次提交，即使該檔案
        實際落在本票宣告的目錄下且 git status 回報為變更。"""
        declared = ["a/dir"]
        status_output = " M a/dir/mine.py\0?? a/dir/other_session.py\0"
        claude_dir = tmp_path / ".claude"
        claude_dir.mkdir()
        (claude_dir / "dispatch-active.json").write_text(
            json.dumps({
                "dispatches": [
                    {"ticket_id": _TICKET_ID, "files": ["a/dir/mine.py"]},
                    {"ticket_id": "0.2.1-W3-OTHER", "files": ["a/dir/other_session.py"]},
                ]
            }),
            encoding="utf-8",
        )
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch("os.path.isdir", return_value=True), \
             patch.object(track_commit, "get_ticket_state_root", return_value=tmp_path), \
             patch.object(track_commit, "_git_status_porcelain", return_value=status_output), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "committed", "commit_sha": "ccc333", "error": None},
             ) as mock_commit:
            rc = track_commit.execute_commit(_args(["a/dir"]), _VERSION)

        assert rc == 0
        mock_commit.assert_called_once()
        called_paths, _ = mock_commit.call_args[0]
        assert called_paths == ["a/dir/mine.py"]
        assert "a/dir/other_session.py" not in called_paths

    def test_directory_expansion_missing_dispatch_file_includes_all_changed(
        self, capsys, tmp_path
    ):
        """dispatch-active.json 不存在時 fail-open：不排除任何檔案（既有
        行為不變，回歸防護）。"""
        declared = ["a/dir"]
        status_output = " M a/dir/file1.py\0?? a/dir/file2.py\0"
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch("os.path.isdir", return_value=True), \
             patch.object(track_commit, "get_ticket_state_root", return_value=tmp_path), \
             patch.object(track_commit, "_git_status_porcelain", return_value=status_output), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "committed", "commit_sha": "ddd444", "error": None},
             ) as mock_commit:
            rc = track_commit.execute_commit(_args(["a/dir"]), _VERSION)

        assert rc == 0
        called_paths, _ = mock_commit.call_args[0]
        assert set(called_paths) == {"a/dir/file1.py", "a/dir/file2.py"}


class TestEmptyTreeWorktreeHint:
    """0.2.1-W3-1323（3-H 案 3）：空 tree 短路訊息須明確提示 --worktree，
    避免代理人在主倉庫 cwd 對 linked worktree 內變更零感知時，把此 exit 0
    誤判為「已提交」。"""

    def test_empty_status_message_hints_worktree_flag(self, capsys):
        declared = ["a/b.py"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch("os.getcwd", return_value="/repo"), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "empty", "commit_sha": None, "error": None},
             ):
            rc = track_commit.execute_commit(_args(["a/b.py"]), _VERSION)

        assert rc == 0  # 保持既有相容性：真正無變更仍為成功，非改為阻擋
        out = capsys.readouterr().out
        assert "worktree" in out
        assert "--worktree" in out


class TestResolveRepoRoot:
    """_resolve_repo_root：--worktree 未指定沿用既有行為；指定時改綁定
    該路徑對應的 git repo root（0.2.1-W4-017）。"""

    def test_no_worktree_falls_back_to_resolve_project_cwd(self):
        with patch.object(track_commit, "resolve_project_cwd", return_value="/repo"):
            result = track_commit._resolve_repo_root(None)

        assert result == "/repo"

    def test_worktree_given_uses_its_own_toplevel(self):
        def fake_run(cmd, **kwargs):
            out = (
                "worktree /repo\n\nworktree /worktrees/wt1\n"
                if "worktree" in cmd else "/worktrees/wt1\n"
            )
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=out, stderr="")

        with patch.object(track_commit, "resolve_project_cwd", return_value="/repo"), \
             patch.object(track_commit.subprocess, "run", side_effect=fake_run) as mock_run:
            result = track_commit._resolve_repo_root("/worktrees/wt1")

        assert result == "/worktrees/wt1"
        assert mock_run.call_args_list[0].kwargs["cwd"] == "/worktrees/wt1"

    def test_worktree_not_a_git_dir_returns_none(self):
        completed = subprocess.CompletedProcess(
            args=[], returncode=128, stdout="", stderr="not a git repository"
        )
        with patch.object(track_commit.subprocess, "run", return_value=completed):
            result = track_commit._resolve_repo_root("/not/a/repo")

        assert result is None


class TestExecuteCommitWorktreeOption:
    """execute_commit 對 --worktree 引數的處理（0.2.1-W4-017）。"""

    def test_worktree_option_forwarded_to_commit_files_isolated_cwd(self, capsys):
        declared = ["a/b.py"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(
                 track_commit, "_resolve_repo_root", return_value="/worktrees/wt1"
             ) as mock_resolve, \
             patch("os.getcwd", return_value="/repo"), \
             patch.object(
                 track_commit,
                 "commit_files_isolated",
                 return_value={"status": "committed", "commit_sha": "wt123", "error": None},
             ) as mock_commit:
            rc = track_commit.execute_commit(
                _args(["a/b.py"], worktree="/worktrees/wt1"), _VERSION
            )

        assert rc == 0
        mock_resolve.assert_called_once_with("/worktrees/wt1")
        assert mock_commit.call_args.kwargs["cwd"] == "/worktrees/wt1"

    def test_invalid_worktree_rejected_before_commit(self, capsys):
        declared = ["a/b.py"]
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "_resolve_repo_root", return_value=None), \
             patch.object(track_commit, "commit_files_isolated") as mock_commit:
            rc = track_commit.execute_commit(
                _args(["a/b.py"], worktree="/not/a/repo"), _VERSION
            )

        assert rc == 1
        mock_commit.assert_not_called()
        out = capsys.readouterr().out
        assert "/not/a/repo" in out


class TestWriteScopeHardening:
    """0.5.0-W1-390：symlink 與他 repo --worktree 皆拒絕提交（E2）。"""

    @staticmethod
    def _commit(repo, files, declared, worktree=None):
        with patch.object(track_commit, "load_ticket", return_value=_ticket(declared)), \
             patch.object(track_commit, "resolve_project_cwd", return_value=str(repo)), \
             patch.object(track_commit, "commit_files_isolated",
                          return_value={"status": "committed", "commit_sha": "x1",
                                        "error": None}) as mock_commit:
            rc = track_commit.execute_commit(_args(files, worktree=worktree), _VERSION)
        return rc, mock_commit

    def test_symlink_file_rejected(self, tmp_path):
        (tmp_path / "real.py").write_text("x")
        (tmp_path / "link.py").symlink_to(tmp_path / "real.py")
        rc, mock_commit = self._commit(tmp_path, ["link.py"], ["link.py"])
        assert rc == 1
        mock_commit.assert_not_called()

    def test_symlink_dir_outside_repo_rejected(self, tmp_path):
        repo, outside = tmp_path / "repo", tmp_path / "outside"
        repo.mkdir()
        outside.mkdir()
        (outside / "f.py").write_text("x")
        (repo / "sub").symlink_to(outside, target_is_directory=True)
        rc, mock_commit = self._commit(repo, ["sub/f.py"], ["sub"])
        assert rc == 1
        mock_commit.assert_not_called()

    def test_regular_file_still_commits(self, tmp_path):
        (tmp_path / "ok.py").write_text("x")
        rc, mock_commit = self._commit(tmp_path, ["ok.py"], ["ok.py"])
        assert rc == 0
        mock_commit.assert_called_once()

    def _commit_dir(self, repo, status_output):
        with patch.object(track_commit, "_git_status_porcelain",
                          return_value=status_output), \
             patch.object(track_commit, "get_ticket_state_root",
                          return_value=repo):
            return self._commit(repo, ["d"], ["d"])

    def test_symlink_under_directory_declaration_rejected(self, tmp_path):
        """0.5.0-W1-398.1（E2）：目錄展開出的 symlink 檔不得進入提交。"""
        (tmp_path / "d").mkdir()
        (tmp_path / "d" / "real.py").write_text("x")
        (tmp_path / "d" / "link.py").symlink_to(tmp_path / "d" / "real.py")
        rc, mock_commit = self._commit_dir(
            tmp_path, "?? d/real.py\0?? d/link.py\0"
        )
        assert rc == 1
        mock_commit.assert_not_called()

    def test_regular_files_under_directory_declaration_commit(self, tmp_path):
        """E1：目錄宣告下一般檔案照常提交。"""
        (tmp_path / "d").mkdir()
        (tmp_path / "d" / "real.py").write_text("x")
        rc, mock_commit = self._commit_dir(tmp_path, "?? d/real.py\0")
        assert rc == 0
        mock_commit.assert_called_once()

    def test_foreign_repo_worktree_rejected(self, tmp_path):
        main, foreign = tmp_path / "main", tmp_path / "foreign"
        for d in (main, foreign):
            d.mkdir()
            subprocess.run(["git", "init", "-q", str(d)], check=True)
        rc, mock_commit = self._commit(
            main, ["ok.py"], ["ok.py"], worktree=str(foreign)
        )
        assert rc == 1
        mock_commit.assert_not_called()

    def test_worktree_list_failure_rejected(self, tmp_path):
        """保守一側：git worktree list 失敗時拒絕。"""
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        failed = subprocess.CompletedProcess([], 128, "", "boom")
        real_run = subprocess.run

        def fake_run(cmd, *a, **kw):
            return failed if "worktree" in cmd else real_run(cmd, *a, **kw)

        with patch.object(subprocess, "run", side_effect=fake_run):
            rc, mock_commit = self._commit(
                tmp_path, ["ok.py"], ["ok.py"], worktree=str(tmp_path)
            )
        assert rc == 1
        mock_commit.assert_not_called()


class TestLinkedWorktreeEndToEnd:
    """真實 tmp repo + git worktree add 場景：新檔可 add、已修改檔不再
    誤判空 tree，commit 落在 worktree 分支，主 repo 共用 index 未被觸碰
    （0.2.1-W4-017 acceptance 1）。"""

    @pytest.fixture
    def repo_and_worktree(self, tmp_path):
        main_repo = tmp_path / "main"
        main_repo.mkdir()
        _git(main_repo, "init", "-q", "-b", "main")
        _git(main_repo, "config", "user.email", "test@example.com")
        _git(main_repo, "config", "user.name", "Test")

        tracked = main_repo / "tracked.py"
        tracked.write_text("original content\n")
        _git(main_repo, "add", "tracked.py")
        _git(main_repo, "commit", "-q", "-m", "init")

        worktree_dir = tmp_path / "wt1"
        _git(main_repo, "worktree", "add", "-q", "-b", "feat/wt1", str(worktree_dir))

        return main_repo, worktree_dir

    def _ticket_declaring(self, files):
        return {"id": _TICKET_ID, "type": "IMP", "where": {"files": files}}

    def test_new_file_in_worktree_committed_to_worktree_branch(self, repo_and_worktree):
        main_repo, worktree_dir = repo_and_worktree
        new_file = worktree_dir / "new_file.py"
        new_file.write_text("new content\n")

        declared = ["tracked.py", "new_file.py"]
        with patch.object(
            track_commit, "load_ticket", return_value=self._ticket_declaring(declared)
        ), patch.object(track_commit, "resolve_project_cwd", return_value=str(main_repo)):
            args = _args(
                ["new_file.py"], message="add new file", worktree=str(worktree_dir)
            )
            rc = track_commit.execute_commit(args, _VERSION)

        assert rc == 0
        # commit 落在 worktree 分支，非主 repo 分支
        wt_log = _git(worktree_dir, "log", "--oneline", "-1").stdout
        assert "add new file" in wt_log
        # 主 repo working tree / index 未被觸碰：檔案不存在於主 repo
        assert not (main_repo / "new_file.py").exists()
        main_status = _git(main_repo, "status", "--porcelain").stdout
        assert main_status.strip() == ""

    def test_modified_file_in_worktree_not_falsely_empty(self, repo_and_worktree):
        main_repo, worktree_dir = repo_and_worktree
        tracked_in_wt = worktree_dir / "tracked.py"
        tracked_in_wt.write_text("original content\nmodified line\n")

        declared = ["tracked.py"]
        with patch.object(
            track_commit, "load_ticket", return_value=self._ticket_declaring(declared)
        ), patch.object(track_commit, "resolve_project_cwd", return_value=str(main_repo)):
            args = _args(
                ["tracked.py"], message="modify tracked file", worktree=str(worktree_dir)
            )
            rc = track_commit.execute_commit(args, _VERSION)

        assert rc == 0
        wt_log = _git(worktree_dir, "log", "--oneline", "-1").stdout
        assert "modify tracked file" in wt_log
        # 主 repo working tree 內容維持原樣，未被誤判為已提交或被覆寫
        assert (main_repo / "tracked.py").read_text() == "original content\n"
        main_status = _git(main_repo, "status", "--porcelain").stdout
        assert main_status.strip() == ""


def _git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True
    )


class TestWorktreeRejectsOwnTicketMd:
    """0.4.0-W1-053：票面依 root 分離設計由主 repo CLI 寫入並自動提交；
    worktree 內的票面副本是舊版本，提交會使合回 main 的票面狀態倒退。
    E1：同批 fixture 下，worktree 提交帶票面 vs 不帶票面，分支內容不同。"""

    @pytest.fixture
    def repo_and_worktree(self, tmp_path):
        main_repo = tmp_path / "main"
        main_repo.mkdir()
        _git(main_repo, "init", "-q", "-b", "main")
        _git(main_repo, "config", "user.email", "test@example.com")
        _git(main_repo, "config", "user.name", "Test")
        (main_repo / "seed.txt").write_text("seed\n")
        _git(main_repo, "add", "seed.txt")
        _git(main_repo, "commit", "-q", "-m", "init")
        worktree_dir = tmp_path / "wt1"
        _git(main_repo, "worktree", "add", "-q", "-b", "feat/wt1", str(worktree_dir))
        (worktree_dir / "docs").mkdir()
        (worktree_dir / "docs" / f"{_TICKET_ID}.md").write_text("stale copy\n")
        (worktree_dir / "prod.py").write_text("x = 1\n")
        return worktree_dir

    def _run(self, worktree_dir, files):
        own = str(worktree_dir / "docs" / f"{_TICKET_ID}.md")
        with patch.object(
            track_commit, "load_ticket", return_value=_ticket(["prod.py"])
        ), patch.object(track_commit, "get_ticket_path", return_value=own), \
             patch.object(track_commit, "resolve_project_cwd",
                          return_value=str(worktree_dir.parent / "main")):
            return track_commit.execute_commit(
                _args(files, worktree=str(worktree_dir)), _VERSION
            )

    def test_product_only_commit_leaves_ticket_md_out_of_branch(
        self, repo_and_worktree
    ):
        wt = repo_and_worktree
        rc = self._run(wt, ["prod.py"])
        assert rc == 0
        files = _git(wt, "show", "--name-only", "--format=", "HEAD").stdout.split()
        assert files == ["prod.py"]

    def test_including_ticket_md_in_worktree_is_rejected(
        self, repo_and_worktree, capsys
    ):
        wt = repo_and_worktree
        head_before = _git(wt, "rev-parse", "HEAD").stdout
        rc = self._run(wt, ["prod.py", f"docs/{_TICKET_ID}.md"])
        out = capsys.readouterr().out
        assert rc != 0
        assert "票面" in out and "主 repo" in out
        assert _git(wt, "rev-parse", "HEAD").stdout == head_before


class TestSharedWorklogRewriteWarning:
    """改寫或刪除含本票票號的工作日誌行：追加後 HEAD 會同時留舊行與新行，
    輸出必須明示未提交的刪除（3.9.0-W1-029）。"""

    _OLD = f"- {_TICKET_ID} 收緊列 v1"
    _NEW = f"- {_TICKET_ID} 收緊列 v2"

    @pytest.fixture
    def worklog_repo(self, tmp_path):
        _git(tmp_path, "init", "-q", "-b", "main")
        _git(tmp_path, "config", "user.email", "t@example.com")
        _git(tmp_path, "config", "user.name", "T")
        log = tmp_path / "worklog.md"
        log.write_text(f"# log\n{self._OLD}\n- other-ticket 行\n")
        _git(tmp_path, "add", "worklog.md")
        _git(tmp_path, "commit", "-q", "-m", "init")
        return tmp_path, log

    def _split(self, repo):
        with patch.object(track_commit, "_build_worklog_path", return_value=repo / "worklog.md"), \
             patch.object(track_commit, "get_ticket_state_root", return_value=repo):
            return track_commit._split_shared_append_files(
                ["worklog.md"], _TICKET_ID, _VERSION, str(repo)
            )

    def test_rewrite_lists_uncommitted_deletion(self, worklog_repo, capsys):
        repo, log = worklog_repo
        log.write_text(f"# log\n{self._NEW}\n- other-ticket 行\n")

        _, appends = self._split(repo)
        out = capsys.readouterr().out

        # 對照：追加只帶新行，HEAD 仍留舊行，提交後 HEAD 會有兩條本票行
        assert appends["worklog.md"].text == f"{self._NEW}\n"
        assert "未提交的刪除" in out
        assert self._OLD in out

    def test_pure_deletion_warns_even_without_new_lines(self, worklog_repo, capsys):
        repo, log = worklog_repo
        log.write_text("# log\n- other-ticket 行\n")

        _, appends = self._split(repo)
        out = capsys.readouterr().out

        assert appends == {}
        assert "未提交的刪除" in out
        assert self._OLD in out

    def test_no_warning_without_deletion(self, worklog_repo, capsys):
        repo, log = worklog_repo
        log.write_text(log.read_text() + f"{self._NEW}\n")

        self._split(repo)

        assert "未提交的刪除" not in capsys.readouterr().out

    def test_other_ticket_deletion_not_reported(self, worklog_repo, capsys):
        repo, log = worklog_repo
        log.write_text(f"# log\n{self._OLD}\n")

        self._split(repo)

        assert "other-ticket" not in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 補提交入口：-F、commit-files、commit --version（以 tmp_path 建真實 git repo）
# ---------------------------------------------------------------------------

_SKILL_DIR = Path(__file__).resolve().parents[2]


def _init_repo(root: Path, branch: str = "main") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", branch)
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "seed.txt").write_text("seed\n")
    _git(root, "add", "seed.txt")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _write(root: Path, rel: str, text: str = "x = 1\n") -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return rel


def _head(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def _head_files(root: Path) -> list:
    return _git(root, "show", "--name-only", "--format=", "HEAD").stdout.split()


def _staged(root: Path) -> list:
    return _git(root, "diff", "--cached", "--name-only").stdout.split()


def _cli_env(root: Path) -> dict:
    env = dict(os.environ)
    env["TICKET_SYSTEM_TEST_ISOLATION"] = "1"
    env["CLAUDE_PROJECT_DIR"] = str(root)
    env["PYTHONPATH"] = str(_SKILL_DIR)
    return env


def _cli(root: Path, *args: str):
    """以真實 CLI 入口在 root 執行 `ticket track ...`。"""
    return subprocess.run(
        [sys.executable, "-m", "ticket_system.scripts.ticket", "track", *args],
        cwd=str(root), env=_cli_env(root), capture_output=True, text=True,
    )


def _write_ticket_md(root: Path, dir_version: str, files: list) -> str:
    major, minor, _ = dir_version.split(".")
    rel = (f"docs/work-logs/v{major}/v{major}.{minor}/v{dir_version}/tickets/"
           f"{_TICKET_ID}.md")
    where = "".join(f"  - {f}\n" for f in files)
    return _write(root, rel, (
        f"---\nid: {_TICKET_ID}\ntitle: t\ntype: IMP\nstatus: in_progress\n"
        f"version: {dir_version}\n"
        f"where:\n  files:\n{where}---\n\n# Execution Log\n"
    ))


@pytest.fixture
def repo(tmp_path):
    return _init_repo(tmp_path / "repo")


class TestMainThreadTicketMdCommit:
    def test_one_command_leaves_other_staged_files_out(self, repo):
        own = _write_ticket_md(repo, _VERSION, ["a.txt"])
        _write(repo, "other.txt")
        _git(repo, "add", "other.txt")

        result = _cli(repo, "commit", _TICKET_ID, "-m", "ticket md", "--", own)

        assert result.returncode == 0, result.stdout + result.stderr
        assert _head_files(repo) == [own]
        assert _staged(repo) == ["other.txt"]


class TestMessageFile:
    _TEXT = "subject `x` $(y)\n\n    indented\n# hash line\n"

    def _assert_verbatim(self, repo):
        assert _git(repo, "log", "-1", "--format=%B").stdout.startswith(self._TEXT)

    def test_commit_files_message_file_is_verbatim(self, repo):
        _write(repo, "a.txt")
        _write(repo, "msg.txt", self._TEXT)

        result = _cli(repo, "commit-files", "-F", "msg.txt", "--", "a.txt")

        assert result.returncode == 0, result.stdout + result.stderr
        self._assert_verbatim(repo)

    def test_commit_message_file_is_verbatim(self, repo):
        _write_ticket_md(repo, _VERSION, ["a.txt"])
        _write(repo, "a.txt")
        _write(repo, "msg.txt", self._TEXT)

        result = _cli(repo, "commit", _TICKET_ID, "--file", "msg.txt", "--", "a.txt")

        assert result.returncode == 0, result.stdout + result.stderr
        self._assert_verbatim(repo)

    @pytest.mark.parametrize("content, expected", [
        (None, "無法讀取 -F"),
        (b"\xff\xfe\x00bad", "無法讀取 -F"),
        (b"  \n\t\n", "內容為空或僅空白"),
    ])
    def test_unusable_message_file_rejected(self, repo, content, expected):
        _write(repo, "a.txt")
        if content is not None:
            (repo / "msg.txt").write_bytes(content)
        before = _head(repo)

        result = _cli(repo, "commit-files", "-F", "msg.txt", "--", "a.txt")

        assert result.returncode == 1, result.stdout + result.stderr
        assert expected in result.stdout
        assert _head(repo) == before

    def test_message_and_file_are_mutually_exclusive(self, repo):
        _write(repo, "a.txt")
        _write(repo, "msg.txt", "m\n")
        before = _head(repo)

        result = _cli(repo, "commit-files", "-m", "m", "-F", "msg.txt", "--", "a.txt")

        assert result.returncode == 2
        assert "not allowed with" in result.stderr
        assert _head(repo) == before


class TestCommitFiles:
    _CORE = ".claude/hooks/zz.py"

    def test_commits_listed_files_only(self, repo):
        _write(repo, "a.txt")
        _write(repo, "staged.txt")
        _git(repo, "add", "staged.txt")

        result = _cli(repo, "commit-files", "-m", "no ticket", "--", "a.txt", "./a.txt")

        assert result.returncode == 0, result.stdout + result.stderr
        assert _head_files(repo) == ["a.txt"]
        assert _staged(repo) == ["staged.txt"]

    def test_missing_file_list_exits_2(self, repo):
        before = _head(repo)

        result = _cli(repo, "commit-files", "-m", "m")

        assert result.returncode == 2
        assert "required: files" in result.stderr
        assert _head(repo) == before

    @pytest.mark.parametrize("target, expected", [
        ("sub", "不接受目錄"),
        ("link.txt", "symlink"),
    ])
    def test_directory_and_symlink_rejected(self, repo, target, expected):
        _write(repo, "sub/b.txt")
        _write(repo, "a.txt")
        os.symlink("a.txt", repo / "link.txt")
        before = _head(repo)

        result = _cli(repo, "commit-files", "-m", "m", "--", "a.txt", target)

        assert result.returncode == 1, result.stdout + result.stderr
        assert expected in result.stdout
        assert _head(repo) == before

    @pytest.mark.parametrize("path", [
        ".claude/lib/zz.py",
        ".claude/hooks/zz.py",
        ".claude/skills/s/zz.py",
        "./.claude/hooks/zz.py",
        "docs/../.claude/hooks/zz.py",
    ])
    def test_core_py_on_protected_branch_rejected(self, repo, path):
        (repo / "docs").mkdir()
        _write(repo, os.path.normpath(path))
        before = _head(repo)

        result = _cli(repo, "commit-files", "-m", "m", "--", path)

        assert result.returncode == 1, result.stdout + result.stderr
        assert "保護分支 main 上不可提交核心 .py" in result.stdout
        assert _head(repo) == before

    def test_core_py_glob_pathspec_does_not_commit(self, repo):
        _write(repo, self._CORE)
        before = _head(repo)

        result = _cli(repo, "commit-files", "-m", "m", "--", ".claude/hooks/*.p?")

        assert result.returncode == 1, result.stdout + result.stderr
        assert _head(repo) == before

    @pytest.mark.parametrize("branch, path", [
        ("feat/x", ".claude/hooks/zz.py"),
        ("main", ".claude/hooks/notes.md"),
        ("main", "src/zz.py"),
    ])
    def test_non_protected_branch_or_non_core_file_commits(self, tmp_path, branch, path):
        repo = _init_repo(tmp_path / "r", branch)
        _write(repo, path)

        result = _cli(repo, "commit-files", "-m", "m", "--", path)

        assert result.returncode == 0, result.stdout + result.stderr
        assert _head_files(repo) == [path]

    def test_detached_head_is_not_protected(self, repo):
        _git(repo, "checkout", "-q", "--detach")
        _write(repo, self._CORE)

        result = _cli(repo, "commit-files", "-m", "m", "--", self._CORE)

        assert result.returncode == 0, result.stdout + result.stderr

    def test_worktree_option_judges_worktree_branch(self, repo, tmp_path):
        wt = tmp_path / "wt"
        _git(repo, "worktree", "add", "-q", "-b", "feat/wt", str(wt))
        _write(wt, self._CORE)

        result = _cli(repo, "commit-files", "-m", "m", "--worktree", str(wt),
                      "--", self._CORE)

        assert result.returncode == 0, result.stdout + result.stderr
        assert _head_files(wt) == [self._CORE]

    def test_invalid_worktree_rejected(self, repo, tmp_path):
        _write(repo, "a.txt")

        result = _cli(repo, "commit-files", "-m", "m",
                      "--worktree", str(tmp_path / "nope"), "--", "a.txt")

        assert result.returncode == 1
        assert "--worktree" in result.stdout

    @pytest.mark.parametrize("loader", [
        {"return_value": None},
        {"side_effect": ImportError("boom")},
    ])
    def test_judgement_failure_is_fail_closed(self, repo, capsys, loader):
        _write(repo, "a.txt")
        before = _head(repo)
        args = argparse.Namespace(message="m", files=["a.txt"], worktree=None)
        with patch.object(track_commit, "resolve_project_cwd", return_value=str(repo)), \
             patch.object(track_commit, "load_claude_lib", **loader):
            rc = track_commit.execute_commit_files(args)

        assert rc == 1
        assert "無法判定分支與檔案類別，拒絕提交" in capsys.readouterr().out
        assert _head(repo) == before

    def test_file_declared_by_active_dispatch_warns_and_commits(self, repo):
        _write(repo, "a.txt")
        _write(repo, ".claude/dispatch-active.json", json.dumps(
            {"dispatches": [{"ticket_id": "T-1", "files": ["a.txt::write"]}]}
        ))

        result = _cli(repo, "commit-files", "-m", "m", "--", "a.txt")

        assert result.returncode == 0, result.stdout + result.stderr
        assert "也在進行中派發的宣告內" in result.stdout
        assert _head_files(repo) == ["a.txt"]

    @pytest.mark.parametrize("message, pushed", [(" ", False), ("real", True)])
    def test_chained_push_follows_commit_exit_code(self, repo, tmp_path, message, pushed):
        remote = tmp_path / "remote.git"
        _git(tmp_path, "init", "-q", "--bare", str(remote))
        _git(repo, "remote", "add", "origin", str(remote))
        _git(repo, "push", "-q", "origin", "main")
        _write(repo, "a.txt")
        before = _git(remote, "rev-parse", "main").stdout

        command = (
            f"{shlex.quote(sys.executable)} -m ticket_system.scripts.ticket track "
            f"commit-files -m {shlex.quote(message)} -- a.txt && git push -q origin main"
        )
        result = subprocess.run(
            command, shell=True, cwd=str(repo), env=_cli_env(repo),
            capture_output=True, text=True,
        )

        assert (result.returncode == 0) is pushed, result.stdout + result.stderr
        assert (_git(remote, "rev-parse", "main").stdout != before) is pushed


def _guard_judge(files: list, dispatches: list) -> bool:
    """裸提交守衛的判定函式（與命令同一份檔案，供比對兩邊結果）。"""
    track_commit.load_claude_lib("git_utils")  # 讓 `lib` 套件可匯入
    path = _SKILL_DIR.parents[1] / "hooks" / "bare_commit_guard" / "staged_scope.py"
    spec = importlib.util.spec_from_file_location("test_staged_scope", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._staged_scope_is_safe_for_bare_commit(files, dispatches)


def _write_dispatches(root: Path, dispatches: list) -> None:
    _write(root, ".claude/dispatch-active.json", json.dumps({"dispatches": dispatches}))


class TestCommitFilesDispatchScope:
    _DISPATCHES = [
        {"ticket_id": "T-1", "files": ["a.txt"]},
        {"ticket_id": "T-2", "files": ["b.txt"]},
    ]

    def _commit(self, repo, files):
        for name in files:
            _write(repo, name)
        return _cli(repo, "commit-files", "-m", "m", "--", *files)

    @pytest.mark.parametrize("files, safe", [
        (["a.txt"], True),
        (["a.txt", "b.txt"], False),
        (["a.txt", "c.txt"], False),
        (["c.txt"], True),
    ], ids=["single", "across", "mixed", "unowned"])
    def test_result_matches_bare_commit_guard(self, repo, files, safe):
        _write_dispatches(repo, self._DISPATCHES)
        before = _head(repo)

        result = self._commit(repo, files)

        assert _guard_judge(files, self._DISPATCHES) is safe
        assert result.returncode == (0 if safe else 1), result.stdout + result.stderr
        assert (_head(repo) != before) is safe

    def test_refusal_names_owners_and_both_ways_out(self, repo):
        _write_dispatches(repo, self._DISPATCHES)

        result = self._commit(repo, ["a.txt", "b.txt"])

        assert "T-1: a.txt" in result.stdout
        assert "T-2: b.txt" in result.stdout
        assert "ticket track commit <票號>" in result.stdout
        assert "ticket track dispatch-check --release" in result.stdout

    def test_ended_session_dispatch_does_not_block(self, repo):
        registry, _lock = track_commit.load_claude_lib("pm_registry").get_registry_paths(
            cwd=str(repo)
        )
        registry.parent.mkdir(parents=True, exist_ok=True)
        registry.write_text(json.dumps({"schema_version": 2, "sessions": {}}))
        _write_dispatches(
            repo, [{**d, "session_id": "ended"} for d in self._DISPATCHES]
        )

        result = self._commit(repo, ["a.txt", "b.txt"])

        assert result.returncode == 0, result.stdout + result.stderr

    def test_judge_load_failure_is_refused(self, repo, capsys):
        _write(repo, "a.txt")
        before = _head(repo)
        real_load = track_commit.load_claude_lib

        def load(name, *args):
            if name == "dispatch_scope":
                raise ImportError("boom")
            return real_load(name, *args)

        args = argparse.Namespace(message="m", files=["a.txt"], worktree=None)
        with patch.object(track_commit, "resolve_project_cwd", return_value=str(repo)), \
             patch.object(track_commit, "load_claude_lib", side_effect=load):
            rc = track_commit.execute_commit_files(args)

        assert rc == 1
        assert "無法判定派發範圍，拒絕提交" in capsys.readouterr().out
        assert _head(repo) == before

    def test_branch_query_failure_is_refused(self, repo, capsys):
        _write(repo, ".claude/hooks/zz.py")
        before = _head(repo)
        git_utils = track_commit.load_claude_lib("git_utils")
        args = argparse.Namespace(
            message="m", files=[".claude/hooks/zz.py"], worktree=None
        )
        with patch.object(track_commit, "resolve_project_cwd", return_value=str(repo)), \
             patch.object(git_utils, "run_git_command", return_value=(False, "boom")):
            rc = track_commit.execute_commit_files(args)

        assert rc == 1
        assert "無法判定分支，拒絕提交：boom" in capsys.readouterr().out
        assert _head(repo) == before

    def test_pre_commit_blocks_are_applied(self, repo, capsys):
        _write(repo, "a.txt")
        before = _head(repo)
        args = argparse.Namespace(message="m", files=["a.txt"], worktree=None)
        with patch.object(track_commit, "resolve_project_cwd", return_value=str(repo)), \
             patch.object(track_commit, "_pre_commit_blocks", return_value=["紅燈"]):
            rc = track_commit.execute_commit_files(args)

        assert rc == 1
        assert "提交前檢查未通過" in capsys.readouterr().out
        assert _head(repo) == before


class TestCommitVersionOption:
    """票檔在版本目錄 0.3.0，票號屬版本 0.2.1。

    不帶旗標時由票檔 version 欄位定位（行為不變）；明示旗標覆蓋該定位，
    故指向沒有該票的版本即找不到票（旗標非空操作的對照）。
    """

    @pytest.mark.parametrize("extra, rc", [
        (["--version", "0.3.0"], 0),
        ([], 0),
        (["--version", "9.9.9"], 1),
    ])
    def test_version_locates_ticket_in_other_version_dir(self, repo, extra, rc):
        _write_ticket_md(repo, "0.3.0", ["a.txt"])
        _write(repo, "a.txt")
        before = _head(repo)

        result = _cli(repo, "commit", _TICKET_ID, *extra, "-m", "m", "--", "a.txt")

        assert result.returncode == rc, result.stdout + result.stderr
        assert (_head(repo) != before) is (rc == 0)

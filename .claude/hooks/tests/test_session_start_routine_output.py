"""SessionStart 四支 hook 的例行輸出：全部正常至多一行，異常時每個異常項仍列出。

覆蓋：session-start-issue-check、session-registry-start、project-init-env-check、
hook-registration-coverage-check。
"""

import importlib.util
import json
import logging
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lib.dispatch_tracker import get_state_file_path, record_dispatch
from lib.pm_registry import _empty_registry, write_registry

HOOKS_DIR = Path(__file__).resolve().parent.parent


def _load(filename: str):
    name = "routine_output_" + filename.replace("-", "_").removesuffix(".py")
    spec = importlib.util.spec_from_file_location(name, HOOKS_DIR / filename)
    module = importlib.util.module_from_spec(spec)
    if str(HOOKS_DIR) not in sys.path:
        sys.path.insert(0, str(HOOKS_DIR))
    spec.loader.exec_module(module)
    return module


issue_hook = _load("session-start-issue-check-hook.py")
registry_hook = _load("session-registry-start-hook.py")
env_hook = _load("project-init-env-check-hook.py")
coverage_hook = _load("hook-registration-coverage-check.py")


# ---------------------------------------------------------------------------
# 待整合觀測
# ---------------------------------------------------------------------------


def _staleness(name: str, urls: int) -> str:
    head = (
        f"[警訊 B][主警訊] 觸發：「{name}」（owner: o）updated_at=A "
        "落後最新觀測 B，超過設定期間 7 天\n  當前結論之後新增的觀測 comment："
    )
    return head + "".join(f"\n  - https://example.invalid/c{i}" for i in range(urls))


class TestIssueCheck:
    def test_no_hits_prints_no_context(self, capsys):
        with patch.object(issue_hook, "setup_hook_logging"), \
                patch.object(issue_hook, "read_json_from_stdin", return_value={"source": "startup"}), \
                patch.object(issue_hook, "_read_owned_issue_numbers", return_value=[54]), \
                patch.object(issue_hook, "_gh_ready", return_value=True), \
                patch.object(issue_hook, "_collect_registry_hits", return_value=[]):
            issue_hook.main()
        assert json.loads(capsys.readouterr().out) == {"suppressOutput": True}

    def test_each_hit_is_one_line_with_count(self):
        output = (
            "[framework-issue] check（comment 數：9）\n\n"
            + _staleness("當前結論", 3) + "\n" + _staleness("當前結論（二）", 2)
            + "\n[輔助] 其他\n  - https://example.invalid/not-counted\n"
        )
        failed = f"{issue_hook.CHECK_FAILED_PREFIX} issue #60 非 0 結束：boom\n"
        lines = issue_hook._build_context("登記檔", [(54, output), (60, failed)]).splitlines()

        assert len(lines) == 5  # 標題、兩個落後區段、一個失敗、查看命令
        assert lines[0].startswith("[待整合觀測] 2 張 issue") and "登記檔" in lines[0]
        assert lines[1].startswith("- tarrragon/claude#54：「當前結論」")
        assert lines[1].endswith("；新觀測 3 則")
        assert lines[2].endswith("；新觀測 2 則")
        assert lines[3] == failed.strip()
        assert lines[4].startswith("查看：") and "section_comment.py check" in lines[4]

    def test_multiline_check_failure_stays_one_line(self):
        failed = f"{issue_hook.CHECK_FAILED_PREFIX} issue #60 非 0 結束：a\nb\n"
        lines = issue_hook._build_context("登記檔", [(60, failed)]).splitlines()
        assert len(lines) == 3 and lines[1].endswith("a b")


# ---------------------------------------------------------------------------
# 閒置代理人
# ---------------------------------------------------------------------------


class TestIdleAgents:
    def _scan(self, root: Path, dispatches):
        for name, ticket_id, session_id in dispatches:
            record_dispatch(root, f"{name} {ticket_id}", ticket_id=ticket_id,
                            session_id=session_id, name=name)
        if dispatches:
            state = get_state_file_path(root)
            data = json.loads(state.read_text(encoding="utf-8"))
            for entry in data["dispatches"]:
                entry["turn_ended_at"] = datetime.now(timezone.utc).isoformat()
            state.write_text(json.dumps(data), encoding="utf-8")
        registry_file = root / ".git" / "pm-registry.json"
        write_registry(registry_file, _empty_registry())
        return registry_hook.scan_idle_agents(root, "self-session", registry_file, logging.getLogger("t"))

    def test_no_candidates_no_output(self, tmp_path):
        (tmp_path / ".claude").mkdir()
        assert self._scan(tmp_path, []) is None

    def test_same_ownership_merged_into_two_lines(self, tmp_path):
        (tmp_path / ".claude").mkdir()
        result = self._scan(tmp_path, [
            ("thyme", "9.9.9-W1-001", "endedaaa-1111"),
            ("thyme", "9.9.9-W1-002", "endedaaa-1111"),
            ("basil", "", "endedbbb-2222"),
            ("sage", "9.9.9-W1-003", "self-session"),
        ])
        body = [l for l in result.splitlines() if l.startswith(("- ", "  處置："))]
        assert len(body) == 4  # 兩個歸屬組，各兩行
        self_line, self_action, orphan_line, orphan_action = body
        assert self_line.startswith("- 本 session 自有：1 筆（sage×1）")
        assert orphan_line.startswith(
            "- 確定孤兒（擁有者 session 已結束）：3 筆（thyme×2、basil×1）｜session endedaaa、endedbbb｜"
        )
        assert "9.9.9-W1-001（查無，非終止狀態" in orphan_line
        assert "9.9.9-W1-002（" in orphan_line
        assert orphan_line.endswith("無票號 1 筆")
        assert orphan_action == "  處置：" + registry_hook._OWNERSHIP_ACTIONS["orphan_confirmed"]
        assert self_action == "  處置：" + registry_hook._OWNERSHIP_ACTIONS["self"]


# ---------------------------------------------------------------------------
# 環境檢查
# ---------------------------------------------------------------------------


class TestEnvCheck:
    def _run(self, *results):
        completed = [subprocess.CompletedProcess([], code, stdout=out, stderr="") for code, out in results]
        with patch.object(env_hook.subprocess, "run", side_effect=completed) as run:
            status, output = env_hook.run_project_init_check(Path("."), logging.getLogger("t"))
        context = env_hook.generate_hook_output(status, output, logging.getLogger("t"))
        calls = [c.args[0] for c in run.call_args_list]
        return calls, context["hookSpecificOutput"]["additionalContext"]

    def test_all_ok_is_one_line(self):
        calls, context = self._run((0, "report"))
        assert calls == [["project-init", "check", "--problems-only"]]
        assert context == "[Project Init] 環境已就緒"

    def test_problem_report_is_passed_through(self):
        calls, context = self._run((1, "[codegraph]\n  索引未建立"))
        assert len(calls) == 1
        assert "[codegraph]" in context

    def test_old_cli_rejecting_flag_is_rerun_without_it(self):
        calls, context = self._run((2, ""), (1, "[codegraph]\n  索引未建立"))
        assert calls == [["project-init", "check", "--problems-only"], ["project-init", "check"]]
        assert "[codegraph]" in context


# ---------------------------------------------------------------------------
# 註冊覆蓋檢查
# ---------------------------------------------------------------------------


class TestCoverage:
    def _root(self, root: Path) -> Path:
        hooks = root / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "a-hook.py").write_text("x = 1\n")
        command = "python3 $CLAUDE_PROJECT_DIR/.claude/hooks/a-hook.py"
        (root / ".claude" / "settings.json").write_text(json.dumps(
            {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command}]}]}}
        ))
        package = root / ".claude" / "skills" / "demo" / "hooks" / "pkg"
        package.mkdir(parents=True)
        (package / "helper.py").write_text("def f():\n    return 1\n")
        return root

    def _run(self, root: Path, monkeypatch, capsys) -> str:
        monkeypatch.setattr(coverage_hook, "__file__", str(root / ".claude" / "hooks" / "x.py"))
        monkeypatch.setattr(coverage_hook, "setup_hook_logging", lambda *_: logging.getLogger("t"))
        monkeypatch.setattr(sys, "argv", ["hook"])
        assert coverage_hook.main() == 0
        return capsys.readouterr().out

    def test_all_ok_is_one_line(self, tmp_path, monkeypatch, capsys):
        out = self._run(self._root(tmp_path), monkeypatch, capsys)
        assert out.splitlines() == ["[HookCheck] 註冊檢查正常：1 個已註冊、0 個排除"]

    def test_unregistered_and_phantom_files_are_listed(self, tmp_path, monkeypatch, capsys):
        root = self._root(tmp_path)
        (root / ".claude" / "hooks" / "lost-hook.py").write_text("x = 1\n")
        skill = root / ".claude" / "skills" / "demo" / "hooks"
        (skill / "main-entry.py").write_text('if __name__ == "__main__":\n    pass\n')
        shebang = skill / "shebang-entry.py"
        shebang.write_text("#!/usr/bin/env python3\n")
        shebang.chmod(0o755)
        (root / ".claude" / "settings.local.json").write_text(json.dumps(
            {"hooks": {"Stop": [{"hooks": [{"type": "command",
             "command": "python3 $CLAUDE_PROJECT_DIR/.claude/hooks/ghost-hook.py"}]}]}}
        ))
        out = self._run(root, monkeypatch, capsys)
        assert "  - lost-hook.py" in out
        assert "  - [skill] demo/hooks/main-entry.py" in out
        assert "  - [skill] demo/hooks/shebang-entry.py" in out
        assert "helper.py" not in out
        assert "ghost-hook.py" in out
        assert "註冊檢查正常" not in out

    def test_fix_flag_keeps_full_report(self, tmp_path, monkeypatch, capsys):
        root = self._root(tmp_path)
        monkeypatch.setattr(coverage_hook, "__file__", str(root / ".claude" / "hooks" / "x.py"))
        monkeypatch.setattr(coverage_hook, "setup_hook_logging", lambda *_: logging.getLogger("t"))
        monkeypatch.setattr(sys, "argv", ["hook", "--fix"])
        coverage_hook.main()
        assert "[HookCheck --fix]" in capsys.readouterr().out

"""rule-usage-sample.py 的測試：計數、期間、角色分欄、只輸出計數。"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "rule-usage-sample.py"
_spec = importlib.util.spec_from_file_location("rule_usage_sample", SCRIPT)
sample = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sample)

SINCE = datetime(2026, 1, 1, tzinfo=timezone.utc)
UNTIL = datetime(2026, 1, 15, tzinfo=timezone.utc)
SECRET = "SECRET-7731"


def _record(block: dict, role: str = "assistant", when: str = "2026-01-05T00:00:00.000Z", **extra) -> str:
    return json.dumps({"type": role, "timestamp": when, "message": {"content": [block]}, **extra}, ensure_ascii=False)


def _tool(name: str, **tool_input) -> str:
    return _record({"type": "tool_use", "name": name, "input": tool_input})


def _denied(text: str) -> str:
    return _record({"type": "tool_result", "is_error": True, "content": text}, role="user")


def _transcript(directory: Path, *lines: str, name: str = "a.jsonl") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("line, mark", [
    (_tool("Read", file_path="/p/a.py"), "會載入：程式碼檔"),
    (_tool("Bash", command="sed -n 1,5p /p/tests/test_a.py"), "會載入：測試檔"),
    (_tool("Bash", command="cat /p/a.md | tail -3"), "可能載不到：Markdown 檔"),
    (_tool("Bash", command="cd /p && cat a.md"), "可能載不到：Markdown 檔"),
    (_tool("Bash", command="python3 -c \"open('a.py')\""), "可能載不到：程式碼檔"),
    (_tool("Bash", command="git commit -m x -- a.txt"), "git commit 帶路徑或 -a"),
    (_tool("Bash", command="ls | LC_ALL=C sort"), "sort 或 uniq 帶 LC_ALL=C"),
    (_tool("Read", file_path="/p/.claude/references/x.md"), "讀過按需層規則文件"),
    (_denied("PreToolUse:Bash hook error: 裸 cd"), "被守衛擋下：Bash"),
    (_record({"type": "text", "text": "抱歉"}), "輸出含道歉詞"),
])
def test_mark_is_counted(tmp_path, line, mark):
    path = _transcript(tmp_path, _tool("Glob", pattern="x"), line)
    assert mark in sample.scan_transcript(path, SINCE, UNTIL)


@pytest.mark.parametrize("line, mark", [
    (_tool("Bash", command="cat /p/a.md | tail -3"), "會載入：Markdown 檔"),
    (_tool("Bash", command="git commit -m x"), "git commit 帶路徑或 -a"),
    (_denied("檔案內容提到 " + "x" * 80 + "PreToolUse:Bash hook error"), "被守衛擋下"),
    (_record({"type": "text", "text": "抱歉"}, role="user"), "輸出含道歉詞"),
])
def test_mark_is_not_counted(tmp_path, line, mark):
    path = _transcript(tmp_path, _tool("Glob", pattern="x"), line)
    assert mark not in sample.scan_transcript(path, SINCE, UNTIL)


def test_loaded_kind_is_not_also_missed(tmp_path):
    path = _transcript(tmp_path, _tool("Bash", command="cat a.py | head"), _tool("Read", file_path="/p/a.py"))
    assert "可能載不到：程式碼檔" not in sample.scan_transcript(path, SINCE, UNTIL)


def test_records_outside_period_are_ignored(tmp_path):
    block = {"type": "tool_use", "name": "Read", "input": {"file_path": "/p/a.py"}}
    path = _transcript(
        tmp_path,
        _record(block, when="2025-12-31T23:59:59.000Z"),
        _record(block, when="2026-01-15T00:00:00.000Z"),
    )
    assert sample.scan_transcript(path, SINCE, UNTIL) is None


def test_report_separates_roles_and_has_only_counts(tmp_path):
    _transcript(tmp_path, _tool("Read", file_path=f"/p/{SECRET}.py"), _record({"type": "text", "text": SECRET}))
    _transcript(tmp_path / "s" / "subagents", _tool("Read", file_path="/p/a.md"))
    out_file = tmp_path / "report.md"

    # 以子行程執行：腳本用 multiprocessing，spawn 的子行程載入不到以檔案路徑匯入的模組
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--projects-dir", str(tmp_path),
         "--since", "2026-01-01", "--until", "2026-01-15", "--out", str(out_file)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )

    report = result.stdout
    assert result.returncode == 0, result.stderr
    assert out_file.read_text(encoding="utf-8") == report
    assert "期間：2026-01-01 到 2026-01-15" in report
    assert "單位數：主線程 1、子代理人 1" in report
    assert "| 會載入：程式碼檔 | 1（100%） | 0（0%） |" in report
    assert "| 會載入：Markdown 檔 | 0（0%） | 1（100%） |" in report
    assert "| 輸出含道歉詞 | 0（0%） | 0（0%） |" in report  # 沒有發生也列出
    assert sample.BLIND_SPOT_NOTE in report
    assert SECRET not in report


def test_missing_or_empty_directory_is_an_error(tmp_path, capsys):
    assert sample.main(["--projects-dir", str(tmp_path / "none")]) == 2
    assert sample.main(["--projects-dir", str(tmp_path)]) == 1
    assert capsys.readouterr().out == ""

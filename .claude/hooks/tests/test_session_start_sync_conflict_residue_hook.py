"""session-start-sync-conflict-residue-hook 測試（tarrragon/claude#54）。

以子程序實跑 hook，CLAUDE_PROJECT_DIR 指向暫存專案，斷言 stdout 的
additionalContext 內容。正反對照（E2）：同步範圍內的標記檔與 .sync-conflicts/
副本要列出；hook-logs 等非同步範圍檔案含標記字樣時不列出、不輸出。
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parent.parent
HOOK_PATH = HOOKS_DIR / "session-start-sync-conflict-residue-hook.py"
SETTINGS_PATH = HOOKS_DIR.parent / "settings.json"

_MARKER_TEXT = "a\n<<<<<<< local\nLOCAL\n=======\nUPSTREAM\n>>>>>>> upstream\nc\n"


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / ".claude").mkdir(parents=True)
    return root


def _write(root: Path, rel: str, text: str = _MARKER_TEXT) -> None:
    target = root / ".claude" / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _run_hook(root: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(root)}
    return subprocess.run(
        [sys.executable, str(HOOK_PATH)],
        input=json.dumps({"hook_event_name": "SessionStart"}),
        capture_output=True, text=True, env=env, timeout=60,
    )


def _context(result: subprocess.CompletedProcess) -> str:
    return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]


def _state_dir(root: Path) -> Path:
    return root / ".claude" / "hook-logs" / "session-start-sync-conflict-residue"


def _log_text(root: Path) -> str:
    return "".join(p.read_text(encoding="utf-8") for p in sorted(_state_dir(root).glob("*.log")))


def _read_count(root: Path) -> int:
    """最後一次執行的讀檔數，取自日誌。"""
    counts = re.findall(r"讀檔=(\d+)", _log_text(root))
    assert counts, "日誌沒有「讀檔=」"
    return int(counts[-1])


def test_no_residue_outputs_nothing(tmp_path):
    root = _project(tmp_path)
    _write(root, "rules/clean.md", "正常內容\n")

    result = _run_hook(root)

    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_lists_sync_conflicts_copies(tmp_path):
    root = _project(tmp_path)
    _write(root, ".sync-conflicts/rules/conflict.md")

    result = _run_hook(root)

    assert result.returncode == 0
    context = _context(result)
    assert "rules/conflict.md" in context
    assert ".sync-conflicts" in context


def test_lists_in_scope_marker_files_but_not_out_of_scope(tmp_path):
    """同一 fixture：hooks/ 下的標記檔列出，hook-logs/ 下的不列出（E2 正反對照）。"""
    root = _project(tmp_path)
    _write(root, "hooks/broken-hook.py")
    _write(root, "hook-logs/some-hook/run.log")

    result = _run_hook(root)

    context = _context(result)
    assert "hooks/broken-hook.py" in context
    assert "hook-logs" not in context


def test_out_of_scope_marker_text_only_outputs_nothing(tmp_path):
    root = _project(tmp_path)
    _write(root, "hook-logs/some-hook/run.log")
    _write(root, "handoff/pending/x.md")

    result = _run_hook(root)

    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_hook_reuses_sync_pull_scan_functions():
    """hook 與 sync-pull 匯入同一份判準函式，不另寫一份。"""
    sys.path.insert(0, str(HOOKS_DIR.parent))
    from lib import sync_conflict_residue

    spec = importlib.util.spec_from_file_location("residue_hook", HOOK_PATH)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)

    assert (hook.scan_changed_conflict_marker_residue
            is sync_conflict_residue.scan_changed_conflict_marker_residue)
    assert hook.detect_conflict_residue is sync_conflict_residue.detect_conflict_residue


def test_second_run_reads_no_file(tmp_path):
    root = _project(tmp_path)
    for name in ("a", "b", "c"):
        _write(root, f"rules/{name}.md", "正常內容\n")

    _run_hook(root)
    assert _read_count(root) == 3
    _run_hook(root)
    assert _read_count(root) == 0

    _write(root, "rules/b.md", "改過的內容\n")
    _run_hook(root)
    assert _read_count(root) == 1


def test_marker_reported_until_removed(tmp_path):
    root = _project(tmp_path)
    _write(root, "rules/a.md", "正常內容\n")
    _run_hook(root)
    _write(root, "rules/a.md")

    assert "rules/a.md" in _context(_run_hook(root))
    assert "rules/a.md" in _context(_run_hook(root))

    _write(root, "rules/a.md", "已解決\n")
    assert _run_hook(root).stdout.strip() == ""


@pytest.mark.parametrize("how", ["copy2_overwrite", "move_in"])
def test_older_mtime_content_is_still_read(tmp_path, how):
    root = _project(tmp_path)
    _write(root, "rules/a.md", "正常內容\n")
    _run_hook(root)
    source = tmp_path / "source.md"
    source.write_text(_MARKER_TEXT, encoding="utf-8")
    os.utime(source, (1_000_000_000, 1_000_000_000))
    if how == "copy2_overwrite":
        name = "rules/a.md"
        shutil.copy2(source, root / ".claude" / name)
    else:
        name = "rules/moved.md"
        shutil.move(str(source), str(root / ".claude" / name))

    assert name in _context(_run_hook(root))


@pytest.mark.parametrize("state", [
    "{壞",
    "[]",
    '{"version":0,"clean":{}}',
    '{"version":1,"clean":[]}',
])
def test_unusable_state_falls_back_to_full_scan(tmp_path, state):
    root = _project(tmp_path)
    _write(root, "rules/clean.md", "正常內容\n")
    _write(root, "rules/broken.md")
    _state_dir(root).mkdir(parents=True)
    (_state_dir(root) / "scan-state.json").write_text(state, encoding="utf-8")

    result = _run_hook(root)

    assert "rules/broken.md" in _context(result)
    assert _read_count(root) == 2
    assert "WARNING" in _log_text(root)


def test_state_write_failure_keeps_report(tmp_path):
    root = _project(tmp_path)
    _write(root, "rules/a.md", "正常內容\n")
    _run_hook(root)  # 先建好當日日誌檔，目錄唯讀後仍可追加
    _write(root, "rules/a.md")
    state_dir = _state_dir(root)
    state_dir.chmod(0o500)
    try:
        if os.access(state_dir, os.W_OK):
            pytest.skip("目前身分不受目錄權限位元限制（root 或 Windows）")
        result = _run_hook(root)
    finally:
        state_dir.chmod(0o700)

    assert result.returncode == 0
    assert "rules/a.md" in _context(result)
    lines = [line for line in result.stderr.splitlines() if "掃描狀態檔寫入失敗" in line]
    assert len(lines) == 1


def test_registered_in_settings_session_start():
    settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    commands = [
        hook["command"]
        for group in settings["hooks"]["SessionStart"]
        for hook in group["hooks"]
    ]
    assert any(c.endswith("/session-start-sync-conflict-residue-hook.py") for c in commands)

"""settings.json 的 hook 命令不得以 python3／python 啟動（Windows 上是 Store 替身）。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

SETTINGS_FILE = Path(__file__).parent.parent.parent / "settings.json"
REGISTRY_FILE = Path(__file__).parent.parent / "hook-dispatch-registry.json"
ROOT = SETTINGS_FILE.parent.parent
# 比對命令開頭的直譯器：可帶目錄、版本號、.exe，或經由 env
_PYTHON_LAUNCH_RE = re.compile(
    r'^\s*"?(?:(?:\S*[/\\])?env\s+)?(?:\S*[/\\])?python(?:\d+(?:\.\d+)?)?(?:\.exe)?"?(?:\s|$)'
)


def _python_launched(commands):
    return [c for c in commands if _PYTHON_LAUNCH_RE.match(c)]


def _hook_commands(settings):
    return [
        hook["command"]
        for groups in settings["hooks"].values()
        for group in groups
        for hook in group["hooks"]
        if "command" in hook
    ]


def test_settings_hooks_are_not_launched_with_python():
    commands = _hook_commands(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))

    assert commands, "讀不到任何 hook 命令，檢查失去鑑別力"
    assert _python_launched(commands) == []


@pytest.mark.parametrize(
    "command",
    [
        "python3 $CLAUDE_PROJECT_DIR/.claude/hooks/a.py",
        "python $CLAUDE_PROJECT_DIR/.claude/hooks/a.py",
        "python3.12 a.py",
        "python.exe a.py",
        "/usr/bin/python3 a.py",
        "/usr/bin/env python3 a.py",
    ],
)
def test_detector_catches_python_launch(command):
    sample = {"hooks": {"SessionStart": [{"hooks": [{"command": command}]}]}}

    assert _python_launched(_hook_commands(sample)) == [command]


@pytest.mark.parametrize(
    "command",
    [
        "uv run --quiet $CLAUDE_PROJECT_DIR/.claude/hooks/a.py",
        "$CLAUDE_PROJECT_DIR/.claude/hooks/python-environment-guard-hook.py",
        "pythonic-tool a.py",
    ],
)
def test_detector_ignores_other_launchers(command):
    assert _python_launched([command]) == []


def _registered_hook_files():
    """settings.json 與分派清單註冊的 hook 檔（相對專案根目錄）。"""
    commands = _hook_commands(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
    paths = {match for c in commands for match in re.findall(r"\.claude/[^\s\"']+\.py", c)}
    registry = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
    paths.update(hook["path"] for group in registry["groups"].values() for hook in group["hooks"])
    return sorted(paths)


def _launch_mismatch(source):
    """回傳 hook 檔直接執行時與註冊方式（uv run）不一致的項目。"""
    problems = []
    if "uv run" not in source.split("\n", 1)[0]:
        problems.append("首行不是 uv run")
    if not re.search(r"^# /// script$", source, re.MULTILINE):
        problems.append("缺 PEP 723 區塊")
    return problems


def test_registered_hook_files_match_uv_launch():
    files = _registered_hook_files()
    assert len(files) > 50, "讀到的註冊 hook 太少，檢查失去鑑別力"
    mismatched = {
        path: problems
        for path in files
        if (problems := _launch_mismatch((ROOT / path).read_text(encoding="utf-8")))
    }

    assert not mismatched


def test_launch_mismatch_detects_python3_shebang_and_missing_metadata():
    assert _launch_mismatch("#!/usr/bin/env python3\nprint(1)\n") == ["首行不是 uv run", "缺 PEP 723 區塊"]
    correct = "#!/usr/bin/env -S uv run --quiet --script\n# /// script\n# ///\n"
    assert _launch_mismatch(correct) == []

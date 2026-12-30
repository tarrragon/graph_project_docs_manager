"""已撤註冊的 hook 不得再出現於註冊來源，且不會被 auto_register_hooks 補登。

清單取自 hook-exclude-list.json 的 notes 中值以「已撤註冊：」開頭的鍵，不寫死。
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

CLAUDE_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CLAUDE_DIR))

from lib.sync_pull_hooks import auto_register_hooks  # noqa: E402

PREFIX = "已撤註冊："
SETTINGS = "settings.json"
REGISTRY = "config/hook-registry.yaml"
EXCLUDE = "hooks/hook-exclude-list.json"
DISPATCH = "hooks/hook-dispatch-registry.json"

# 舊 settings.json 仍註冊、缺檔會擋下派發或 Bash 命令的空殼 hook。寫死不從排除清單
# 推得：檔與清單一起刪時，推得的清單測不到。
PLACEHOLDER_HOOKS = (
    "named-agent-delivery-channel-hint-hook.py",
    "dispatch-staging-phrase-guard-hook.py",
    "tracking-schema-json-staleness-guard-hook.py",
)
AGENT_EVENT = json.dumps({
    "hook_event_name": "PreToolUse",
    "tool_name": "Agent",
    "tool_input": {"name": "worker", "prompt": "讀票並執行", "run_in_background": True},
}, ensure_ascii=False).encode("utf-8")


def _read(relpath: str) -> str:
    return (CLAUDE_DIR / relpath).read_text(encoding="utf-8")


def _withdrawn() -> list:
    notes = json.loads(_read(EXCLUDE)).get("notes", {})
    return sorted(name for name, note in notes.items() if note.startswith(PREFIX))


WITHDRAWN = _withdrawn()


def _fixture(tmp_path: Path) -> Path:
    claude = tmp_path / ".claude"
    for relpath in (SETTINGS, REGISTRY, EXCLUDE, DISPATCH):
        (claude / relpath).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(CLAUDE_DIR / relpath, claude / relpath)
    # 只有 settings.json 列入 sync-preserve 的專案會由清冊補登
    (claude / "sync-preserve.yaml").write_text(
        "preserve:\n  - settings.json\n", encoding="utf-8")
    for name in WITHDRAWN:
        (claude / "hooks" / name).write_text("", encoding="utf-8")
    return claude


def test_withdrawn_list_contains_the_four_hooks():
    assert {
        "file-type-permission-hook.py",
        "framework-rule-edit-skill-trigger-hook.py",
        "task-dispatch-readiness-check.py",
        "5w1h-compliance-check-hook.py",
    } <= set(WITHDRAWN)


@pytest.mark.parametrize("name", WITHDRAWN)
def test_withdrawn_hook_is_unregistered_excluded_and_kept(name):
    assert name not in _read(SETTINGS)
    assert name not in (yaml.safe_load(_read(REGISTRY)).get("hooks") or {})
    assert name not in _read(DISPATCH)
    assert name in json.loads(_read(EXCLUDE))["exclude"]
    assert (CLAUDE_DIR / "hooks" / name).is_file()


def test_auto_register_does_not_restore_withdrawn_hooks(tmp_path):
    claude = _fixture(tmp_path)

    auto_register_hooks(tmp_path)

    settings = (claude / SETTINGS).read_text(encoding="utf-8")
    assert WITHDRAWN
    assert [name for name in WITHDRAWN if name in settings] == []


def test_auto_register_restores_hook_still_listed(tmp_path):
    """對照：清冊列出且未排除時會被補登，證明上一個測試的 fixture 有鑑別力。"""
    name = "file-type-permission-hook.py"
    claude = _fixture(tmp_path)
    (claude / "hooks" / name).write_text("", encoding="utf-8")
    registry = yaml.safe_load((claude / REGISTRY).read_text(encoding="utf-8"))
    registry["hooks"][name] = {"event": "PreToolUse", "matcher": "Edit"}
    (claude / REGISTRY).write_text(
        yaml.safe_dump(registry, allow_unicode=True), encoding="utf-8"
    )
    exclude = json.loads((claude / EXCLUDE).read_text(encoding="utf-8"))
    exclude["exclude"] = [item for item in exclude["exclude"] if item != name]
    (claude / EXCLUDE).write_text(json.dumps(exclude), encoding="utf-8")

    auto_register_hooks(tmp_path)

    assert name in (claude / SETTINGS).read_text(encoding="utf-8")


def test_session_source_diagnostic_stays_registered():
    """其 diagnostic.log 有讀取端（line-board），不在撤除之列。"""
    assert "session-source-diagnostic-hook.py" in _read(SETTINGS)


@pytest.mark.parametrize("name", PLACEHOLDER_HOOKS)
def test_placeholder_hook_exists_executable_and_excluded(name):
    path = CLAUDE_DIR / "hooks" / name
    assert path.is_file()
    assert os.access(path, os.X_OK)
    assert name in json.loads(_read(EXCLUDE))["exclude"]


@pytest.mark.parametrize("payload", [AGENT_EVENT, b"", b"\xff\xfe\x00"],
                         ids=["agent-event", "empty", "non-utf8"])
@pytest.mark.parametrize("name", PLACEHOLDER_HOOKS)
def test_placeholder_hook_allows_silently(name, payload):
    """命令與 settings.json 的註冊同形；缺檔時 uv 以 2 結束，會擋下派發。"""
    result = subprocess.run(
        ["uv", "run", "--quiet", str(CLAUDE_DIR / "hooks" / name)],
        input=payload, capture_output=True, timeout=120,
    )

    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")

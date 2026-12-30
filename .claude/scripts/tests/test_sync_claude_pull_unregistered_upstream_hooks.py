"""settings.json 列入 sync-preserve 時，拉取結束列出上游有註冊而本專案沒有的 hook。"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "sync-claude-pull.py"
_spec = importlib.util.spec_from_file_location("sync_claude_pull_unregistered", _SCRIPT)
assert _spec and _spec.loader
pull = importlib.util.module_from_spec(_spec)
sys.modules["sync_claude_pull_unregistered"] = pull
_spec.loader.exec_module(pull)  # type: ignore[union-attr]

if pull.yaml is None:
    pytest.skip("pyyaml 未安裝", allow_module_level=True)

CMD = "uv run --quiet $CLAUDE_PROJECT_DIR/.claude/hooks/new-hook.py"
STOP_LINE = "hooks.Stop（matcher: （無））: .claude/hooks/new-hook.py"
PRE_ENTRY = {"matcher": "Bash", "hooks": [{"type": "command", "command": CMD}]}
STOP_ENTRY = {"hooks": [{"type": "command", "command": CMD}]}
UPSTREAM = {"hooks": {"PreToolUse": [PRE_ENTRY], "Stop": [STOP_ENTRY]}}
LOCAL = {"hooks": {"PreToolUse": [PRE_ENTRY]}}
STOP_GROUP = {"groups": {"Stop": {"hooks": [{"path": ".claude/hooks/new-hook.py"}]}}}


def _write(path: Path, data: dict | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    path.write_text(text, encoding="utf-8")


def _run(tmp_path: Path, capsys, *, upstream=UPSTREAM, local=LOCAL, preserve=True,
         upstream_group: dict | None = None, local_group: dict | None = None):
    upstream_dir = tmp_path / "upstream"
    claude = tmp_path / "project" / ".claude"
    _write(upstream_dir / "settings.json", upstream)
    _write(claude / "settings.json", local)
    if preserve:
        _write(claude / "sync-preserve.yaml", "preserve:\n  - settings.json\n")
    if upstream_group:
        _write(upstream_dir / "hooks" / "hook-dispatch-registry.json", upstream_group)
    if local_group:
        _write(claude / "hooks" / "hook-dispatch-registry.json", local_group)
    pull.collect_upstream_registrations(upstream_dir)
    pull.report_unregistered_upstream_hooks(tmp_path / "project")
    return capsys.readouterr()


def test_missing_second_event_is_listed(tmp_path, capsys):
    out = _run(tmp_path, capsys).out
    assert STOP_LINE in out
    assert "hooks.PreToolUse" not in out


def test_nothing_listed_without_preserve(tmp_path, capsys):
    assert _run(tmp_path, capsys, preserve=False).out == ""


def test_registration_run_by_local_dispatch_registry_is_not_listed(tmp_path, capsys):
    assert _run(tmp_path, capsys, local_group=STOP_GROUP).out == ""


def test_upstream_dispatch_only_registration_is_listed(tmp_path, capsys):
    out = _run(
        tmp_path, capsys, upstream={"hooks": {}}, local={"hooks": {}},
        upstream_group=STOP_GROUP,
    ).out
    assert STOP_LINE in out


def test_broken_upstream_settings_warns_and_lists_nothing(tmp_path, capsys):
    captured = _run(tmp_path, capsys, upstream="{not json")
    assert "讀不到上游的 hook 註冊" in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("upstream", ["[]", '{"hooks": null}'], ids=["root-list", "hooks-null"])
def test_malformed_upstream_shape_warns_and_lists_nothing(tmp_path, capsys, upstream):
    """對照：正常輸入的列出結果見 test_missing_second_event_is_listed。"""
    captured = _run(tmp_path, capsys, upstream=upstream)
    assert "讀不到上游的 hook 註冊" in captured.err
    assert captured.out == ""


def test_local_settings_with_conflict_markers_warns(tmp_path, capsys):
    captured = _run(tmp_path, capsys, local="<<<<<<< local\n{}\n=======\n{}\n>>>>>>> upstream\n")
    assert "auto_register 已略過" in captured.err
    assert captured.out == ""

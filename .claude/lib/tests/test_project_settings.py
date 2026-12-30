"""project_settings：專案共用設定併入 settings.local.json 的測試。

全部在 tmp_path 的假專案上執行；產生紀錄目錄一併導向 tmp_path。
"""

import json
import logging
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from lib import project_hook_registry, project_settings
from lib.project_settings import sync_project_settings
from lib.sync_exclude_manifest import required_gitignore_entries
from lib.sync_pull_hooks import rebuild_local_hooks_from_registry

LOG = logging.getLogger("test-project-settings")
SOURCE_REL = ".claude/project-integration/project-settings.json"
LOCAL_REL = ".claude/settings.local.json"
BASE = {"permissions": {"allow": ["Bash(make)"], "deny": ["Bash(x)"]}, "env": {"A": "1"}}


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    directory = tmp_path / "state"
    monkeypatch.setattr(project_settings, "get_hook_log_dir", lambda name: directory / name)
    monkeypatch.setattr(project_hook_registry, "get_hook_log_dir", lambda name: directory / name)
    return directory


@pytest.fixture
def root(tmp_path, state_dir):
    project = tmp_path / "project"
    (project / ".claude" / "project-integration").mkdir(parents=True)
    return project


def _put(root: Path, rel: str, data) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def _local(root: Path) -> dict:
    return json.loads((root / LOCAL_REL).read_text(encoding="utf-8"))


def _run(root: Path) -> str:
    return sync_project_settings(root, LOG)


def _record(root: Path) -> Path:
    return project_settings.record_path(root)


class TestMerge:
    def test_empty_local_gets_all_then_rerun_is_noop(self, root):
        _put(root, SOURCE_REL, BASE)
        _put(root, LOCAL_REL, {})

        report = _run(root)

        assert _local(root) == BASE
        assert "重新啟動 session 後生效" in report
        assert "permissions/allow" in report
        path = root / LOCAL_REL
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        assert _run(root) == ""
        assert (path.read_bytes(), path.stat().st_mtime_ns) == before

    def test_missing_local_file_is_created(self, root):
        _put(root, SOURCE_REL, BASE)

        _run(root)

        assert _local(root) == BASE

    def test_local_values_are_kept_and_conflict_reported(self, root):
        _put(root, SOURCE_REL, BASE)
        _put(root, LOCAL_REL, {"permissions": {"allow": ["Bash(mine)"]}, "env": {"A": "9", "B": "2"},
                               "outputStyle": "x"})

        report = _run(root)

        local = _local(root)
        assert local["permissions"]["allow"] == ["Bash(mine)", "Bash(make)"]
        assert local["env"] == {"A": "9", "B": "2"}
        assert local["outputStyle"] == "x"
        assert "env/A" in report
        assert "env/B" not in report

    def test_source_update_applies_when_local_untouched(self, root):
        _put(root, SOURCE_REL, {"env": {"A": "1"}})
        _run(root)
        _put(root, SOURCE_REL, {"env": {"A": "2"}})

        _run(root)

        assert _local(root) == {"env": {"A": "2"}}

    def test_user_edit_of_written_value_is_kept(self, root):
        _put(root, SOURCE_REL, {"env": {"A": "1"}})
        _run(root)
        _put(root, LOCAL_REL, {"env": {"A": "9"}})

        report = _run(root)

        assert _local(root) == {"env": {"A": "9"}}
        assert "env/A" in report

    def test_bool_and_int_are_different_values(self, root):
        """紀錄值 true、本機值 1：視為用戶改過，來源移除時不刪。"""
        _put(root, LOCAL_REL, {"env": {"F": 1}})
        _put(root, SOURCE_REL, {})
        record = _record(root)
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({"items": [], "values": [[["env", "F"], True]]}), encoding="utf-8")

        _run(root)

        assert _local(root) == {"env": {"F": 1}}
        assert _local(root)["env"]["F"] is not True

    def test_type_conflict_keeps_local(self, root):
        _put(root, SOURCE_REL, BASE)
        _put(root, LOCAL_REL, {"permissions": "custom"})

        report = _run(root)

        assert _local(root)["permissions"] == "custom"
        assert "permissions" in report


class TestRemoval:
    def test_removed_item_leaves_preexisting_local_item(self, root):
        _put(root, LOCAL_REL, {"permissions": {"allow": ["Read", "Mine"]}})
        _put(root, SOURCE_REL, {"permissions": {"allow": ["make", "Read"]}})
        _run(root)
        _put(root, SOURCE_REL, {"permissions": {"allow": ["npm"]}})

        _run(root)

        assert _local(root)["permissions"]["allow"] == ["Read", "Mine", "npm"]

    def test_removed_value_is_deleted_only_if_unchanged(self, root):
        _put(root, SOURCE_REL, {"env": {"A": "1", "B": "1"}})
        _run(root)
        _put(root, LOCAL_REL, {"env": {"A": "1", "B": "9"}})
        _put(root, SOURCE_REL, {})

        _run(root)

        assert _local(root) == {"env": {"B": "9"}}

    def test_keys_containing_slash(self, root):
        _put(root, SOURCE_REL, {"env": {"a/b": "1", "a": "2"}})
        _run(root)
        _put(root, SOURCE_REL, {"env": {"a": "2"}})

        _run(root)

        assert _local(root) == {"env": {"a": "2"}}

    def test_old_record_entry_of_unaccepted_key_is_removed(self, root):
        """紀錄格式不變：舊版本寫入的、現在不收的鍵，來源不再有時照紀錄移除。"""
        _put(root, LOCAL_REL, {"outputStyle": "x", "keep": 1})
        _put(root, SOURCE_REL, {})
        record = _record(root)
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({"items": [], "values": [[["outputStyle"], "x"]]}), encoding="utf-8")

        _run(root)

        assert _local(root) == {"keep": 1}

    def test_deleted_source_removes_recorded_entries_and_record(self, root):
        _put(root, LOCAL_REL, {"env": {"MINE": "1"}})
        _put(root, SOURCE_REL, BASE)
        _run(root)
        (root / SOURCE_REL).unlink()

        report = _run(root)

        assert _local(root) == {"permissions": {"allow": [], "deny": []}, "env": {"MINE": "1"}}
        assert "更新 settings.local.json" in report
        assert not _record(root).exists()
        assert _run(root) == ""

    @pytest.mark.parametrize("broken", [
        "not json", "[]", '{"items": 1, "values": []}', '{"items": [[1, 2]], "values": []}',
    ])
    def test_broken_record_only_adds(self, root, caplog, broken):
        _put(root, SOURCE_REL, {"permissions": {"allow": ["a"]}})
        _run(root)
        _record(root).write_text(broken, encoding="utf-8")
        _put(root, SOURCE_REL, {"permissions": {"allow": ["b"]}})

        with caplog.at_level(logging.WARNING):
            _run(root)

        assert _local(root)["permissions"]["allow"] == ["a", "b"]
        assert "紀錄" in caplog.text


class TestFailureInputs:
    @pytest.mark.parametrize("source, local, name", [
        ("{bad", '{"x": 1}', "project-settings.json"),
        ("[]", '{"x": 1}', "project-settings.json"),
        ('{"hooks": {}}', '{"x": 1}', "project-settings.json"),
        ('{"env": {"A": "1"}}', "{bad", "settings.local.json"),
        ('{"env": {"A": "1"}}', "[]", "settings.local.json"),
    ])
    def test_local_untouched_and_reported(self, root, source, local, name):
        _put(root, SOURCE_REL, source)
        path = _put(root, LOCAL_REL, local)
        before = path.read_bytes()

        report = _run(root)

        assert path.read_bytes() == before
        assert not _record(root).exists()
        assert name in report
        assert "未改動" in report
        assert report.split(name, 1)[1].strip("： \n")

    def test_unreadable_source_is_reported_not_treated_as_deleted(self, root):
        _put(root, SOURCE_REL, BASE)
        _run(root)
        (root / SOURCE_REL).unlink()
        (root / SOURCE_REL).mkdir()

        report = _run(root)

        assert _local(root) == BASE
        assert "project-settings.json" in report

class TestAcceptedKeys:
    @pytest.mark.parametrize("source", [
        {"env": {"A": "1"}},
        {"permissions": {"allow": ["a"]}},
        {"permissions": {"deny": ["d"]}},
        {"permissions": {"ask": ["q"]}},
        {"permissions": {"additionalDirectories": ["../x"]}},
    ])
    def test_accepted_key_is_merged(self, root, source):
        _put(root, SOURCE_REL, source)

        _run(root)

        assert _local(root) == source

    @pytest.mark.parametrize("rejected, name", [
        ({"skipDangerousModePermissionPrompt": True}, "skipDangerousModePermissionPrompt"),
        ({"useAutoModeDuringPlan": False}, "useAutoModeDuringPlan"),
        ({"permissions": {"allow": ["b"], "defaultMode": "plan"}}, "permissions.defaultMode"),
    ])
    def test_unaccepted_key_rejects_whole_file(self, root, rejected, name):
        _put(root, SOURCE_REL, {"env": {"A": "1"}})
        _run(root)
        path, record = root / LOCAL_REL, _record(root)
        before = (path.read_bytes(), record.read_bytes())
        _put(root, SOURCE_REL, dict({"env": {"A": "2", "B": "1"}}, **rejected))

        report = _run(root)

        assert (path.read_bytes(), record.read_bytes()) == before
        assert name in report
        assert "未改動" in report

    @pytest.mark.parametrize("source, name", [
        ({"permissions": ["a"]}, "permissions"),
        ({"permissions": {"allow": "a"}}, "permissions.allow"),
        ({"env": "A=1"}, "env"),
        ({"env": {"A": {"b": "1"}}}, "env.A"),
    ])
    def test_wrong_shape_rejects_whole_file(self, root, source, name):
        _put(root, SOURCE_REL, source)

        report = _run(root)

        assert not (root / LOCAL_REL).exists()
        assert name in report

    @pytest.mark.parametrize("bad, name", [
        ({"permissions": {"allow": ["b", {"x": "1"}]}}, "permissions.allow"),
        ({"permissions": {"allow": ["b", 1]}}, "permissions.allow"),
        ({"env": {"N": 1}}, "env.N"),
        ({"env": {"F": True}}, "env.F"),
    ])
    def test_non_string_value_rejects_whole_file(self, root, bad, name):
        _put(root, SOURCE_REL, {"env": {"A": "1"}})
        _run(root)
        path, record = root / LOCAL_REL, _record(root)
        before = (path.read_bytes(), record.read_bytes())
        _put(root, SOURCE_REL, bad)

        report = _run(root)

        assert (path.read_bytes(), record.read_bytes()) == before
        assert name in report
        assert "未改動" in report

    def test_hooks_report_points_to_registry(self, root):
        _put(root, SOURCE_REL, {"hooks": {}})

        assert "hook-registry.yaml" in _run(root)


class TestAtomicWrite:
    @pytest.mark.parametrize("failing", ["replace", "fsync"])
    def test_failure_midway_keeps_file_and_leaves_no_temp(self, root, monkeypatch, failing):
        path = _put(root, LOCAL_REL, {"env": {"MINE": "1"}})
        _put(root, SOURCE_REL, BASE)
        before = (path.read_bytes(), sorted(p.name for p in path.parent.iterdir()))

        def fail(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(project_settings.os, failing, fail)
        report = _run(root)

        assert (path.read_bytes(), sorted(p.name for p in path.parent.iterdir())) == before
        assert "disk full" in report
        assert not _record(root).exists()

    def test_file_mode_is_preserved(self, root):
        path = _put(root, LOCAL_REL, {})
        path.chmod(0o640)
        _put(root, SOURCE_REL, BASE)

        _run(root)

        assert _local(root) == BASE
        assert stat.S_IMODE(path.stat().st_mode) == 0o640

    def test_symlink_is_kept_and_target_updated(self, root, tmp_path):
        target = _put(tmp_path, "elsewhere/real-settings.json", {})
        link = root / LOCAL_REL
        link.symlink_to(target)
        _put(root, SOURCE_REL, BASE)

        _run(root)

        assert link.is_symlink()
        assert json.loads(target.read_text(encoding="utf-8")) == BASE


class TestNoSource:
    def test_local_not_created(self, root):
        assert _run(root) == ""
        assert not (root / LOCAL_REL).exists()
        assert not _record(root).exists()

    def test_broken_local_not_read(self, root):
        path = _put(root, LOCAL_REL, "{bad")

        assert _run(root) == ""
        assert path.read_text(encoding="utf-8") == "{bad"


HOOK_SCRIPT = Path(__file__).resolve().parents[2] / "hooks" / "project-hook-registry-sync-hook.py"


def _add_manifest(root: Path) -> None:
    _put(root, ".claude/project-integration/hooks/a.py", "# hook\n")
    _put(root, ".claude/project-integration/hook-registry.yaml",
         "version: 1\nhooks:\n  a.py:\n    script: .claude/project-integration/hooks/a.py\n"
         "    event: Stop\n")


def _run_hook(root: Path, tmp_path: Path):
    """以子行程執行 SessionStart hook；專案根、HOME 與日誌根都導到 tmp_path。"""
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(root), HOME=str(tmp_path / "home"),
               HOOK_TEST_ISOLATION="1")
    done = subprocess.run([sys.executable, str(HOOK_SCRIPT)], cwd=root, env=env, input="",
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return done


class TestEntryPoints:
    def test_pull_finalize_does_not_apply_settings(self, root):
        _put(root, SOURCE_REL, BASE)
        _add_manifest(root)

        report = rebuild_local_hooks_from_registry(root)

        assert set(_local(root)) == {"hooks"}
        assert "project-settings-sync" not in report

    def test_pull_finalize_without_manifest_creates_nothing(self, root):
        _put(root, SOURCE_REL, BASE)

        rebuild_local_hooks_from_registry(root)

        assert not (root / LOCAL_REL).exists()

    def test_hook_applies_settings_and_hooks_then_rerun_is_noop(self, root, tmp_path):
        _put(root, SOURCE_REL, BASE)
        _add_manifest(root)

        done = _run_hook(root, tmp_path)

        local = _local(root)
        assert local["permissions"] == BASE["permissions"]
        assert local["env"] == BASE["env"]
        assert "Stop" in local["hooks"]
        assert "[project-settings-sync]" in done.stderr
        assert list((root / ".claude/hook-logs/project-settings-sync").glob("generated-*.json"))
        before = (root / LOCAL_REL).read_bytes()
        _run_hook(root, tmp_path)
        assert (root / LOCAL_REL).read_bytes() == before

    @pytest.mark.parametrize("source, reason", [
        ("{bad", "Expecting property name"),
        ('{"env": {"A": "1"}, "skipDangerousModePermissionPrompt": true}',
         "skipDangerousModePermissionPrompt"),
    ])
    def test_hook_passes_with_visible_reason_on_bad_source(self, root, tmp_path, source, reason):
        _put(root, SOURCE_REL, source)
        _add_manifest(root)

        done = _run_hook(root, tmp_path)

        assert reason in done.stderr
        assert reason in done.stdout  # additionalContext
        assert set(_local(root)) == {"hooks"}
        assert "Stop" in _local(root)["hooks"]

    @pytest.mark.parametrize("rel, text", [
        (".claude/settings.json", "{bad"),
        (".claude/project-integration/hook-registry.yaml", "version: 2\n"),
    ])
    def test_hook_reports_both_on_registry_early_returns(self, root, tmp_path, rel, text):
        _put(root, SOURCE_REL, BASE)
        _put(root, rel, text)

        done = _run_hook(root, tmp_path)

        assert "[project-settings-sync]" in done.stderr
        assert "[project-hook-registry-sync]" in done.stderr
        assert _local(root) == BASE

    def test_hook_reports_settings_only_without_manifest(self, root, tmp_path):
        _put(root, SOURCE_REL, BASE)

        done = _run_hook(root, tmp_path)

        assert "[project-settings-sync]" in done.stderr
        assert "[project-hook-registry-sync]" not in done.stderr

    def test_source_file_is_not_git_ignored(self, root):
        _put(root, SOURCE_REL, BASE)
        _put(root, ".gitignore", "\n".join(sorted(required_gitignore_entries())) + "\n")
        subprocess.run(["git", "init", "-q", str(root)], check=True)

        def ignored(rel):
            return subprocess.run(["git", "-C", str(root), "check-ignore", "-q", rel]).returncode

        assert ignored(LOCAL_REL) == 0
        assert ignored(SOURCE_REL) == 1

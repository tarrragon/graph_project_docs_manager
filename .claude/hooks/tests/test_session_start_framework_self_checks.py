"""框架自身內容的檢查改由測試執行（原為 SessionStart hook）。

直接呼叫各 hook 的檢查函式，不跑 main。每支一個現況測試、一個該紅輸入。
該紅輸入測試一律執行。現況測試讀實際 repo 內容，依兩個條件略過：

- MASTER_ONLY：全部現況測試。角色不是 master（CLAUDE.md 第一行無主控方標記）
  時略過，因下游自己的 skill、pattern、agent 不在本檔基線內。下游需要時手動
  執行各 hook 檔。
- RELEASE_ONLY：另加在內容隨文件修改變動的五項（檔案行數清單、SKILL 體量清單、
  auto-load 上限、skill 禁用詞清單、error-pattern 索引）。只改文件的合併會
  選到本檔，但沒有帶下列變數，這五項照樣略過；不設此條件會讓那些合併與定期
  全套件變紅。發版前在 .claude/hooks 執行：
  FRAMEWORK_RELEASE_CHECK=1 uv run pytest tests/test_session_start_framework_self_checks.py

sync-exclusion-channel-parity-check-hook 不在此重寫：
test_sync_exclusion_channel_parity_check_hook.py 的
test_real_channels_are_consistent_today 與 test_real_channels_drift_is_detected
已是現況與該紅輸入。

已知清單只減不增：斷言用集合相等，改善後自清單刪除。
"""

import importlib.util
import json
import logging
import os
import shutil
import sys
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parents[1]
CLAUDE_DIR = HOOKS_DIR.parent
ROOT = CLAUDE_DIR.parent
SKILLS_DIR = CLAUDE_DIR / "skills"
for _path in (CLAUDE_DIR, HOOKS_DIR, CLAUDE_DIR / "scripts"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

_LOGGER = logging.getLogger(__name__)

from lib.framework_role import detect_pusher_role  # noqa: E402

MASTER_ONLY = pytest.mark.skipif(
    detect_pusher_role(ROOT)[0] != "master",
    reason="現況檢查只在框架上游執行",
)
RELEASE_ONLY = pytest.mark.skipif(
    os.environ.get("FRAMEWORK_RELEASE_CHECK") != "1",
    reason="內容隨文件修改變動，發版前以 FRAMEWORK_RELEASE_CHECK=1 執行",
)

KNOWN_TERM_HITS: set = {
    ("asd-ste100/references/zh-TW-lexicon.md", "信息"),
    ("asd-ste100/references/zh-TW-lexicon.md", "數據"),
    ("asd-ste100/references/zh-TW-lexicon.md", "文檔"),
    ("asd-ste100/references/zh-TW-lexicon.md", "智能"),
    ("asd-ste100/references/zh-TW-lexicon.md", "硬件"),
    ("asd-ste100/references/zh-TW-lexicon.md", "視頻"),
    ("asd-ste100/references/zh-TW-lexicon.md", "軟件"),
    ("asd-ste100/references/zh-TW-lexicon.md", "默認"),
    ("compositional-writing/CHANGELOG.md", "視頻"),
    ("compositional-writing/CHANGELOG.md", "默認"),
    ("compositional-writing/SKILL.md", "視頻"),
    ("compositional-writing/references/cross-strait-terms.md", "視頻"),
    ("compositional-writing/references/cross-strait-terms.md", "默認"),
    ("compositional-writing/references/keyword-bank.md", "視頻"),
    (
        "compositional-writing/references/principles/keyword-pattern-does-not-transfer-across-genres.md",
        "視頻",
    ),
    ("compositional-writing/references/principles/regional-idioms-evade-keyword-bank.md", "視頻"),
    ("compositional-writing/references/principles/regional-idioms-evade-keyword-bank.md", "默認"),
}

KNOWN_OVERSIZED: set = {
    ".claude/pm-rules/askuserquestion-rules.md",
    ".claude/pm-rules/monorepo-version-strategy.md",
    ".claude/pm-rules/parallel-dispatch.md",
    ".claude/pm-rules/session-switching-sop.md",
    ".claude/pm-rules/skip-gate.md",
    ".claude/pm-rules/tdd-flow.md",
    ".claude/pm-rules/ticket-body-schema.md",
    ".claude/pm-rules/ticket-lifecycle.md",
    ".claude/pm-rules/verification-framework.md",
    ".claude/pm-rules/version-progression.md",
    ".claude/pm-rules/worktree-operations.md",
    ".claude/references/acceptance-auditor-details.md",
    ".claude/references/acceptance-criteria-templates.md",
    ".claude/references/agent-authoring-guide.md",
    ".claude/references/agent-dispatch-template.md",
    ".claude/references/agent-self-check-template.md",
    ".claude/references/askuserquestion-scene-details.md",
    ".claude/references/bash-tool-usage-details.md",
    ".claude/references/code-smell-checklist.md",
    ".claude/references/decision-tree-checkpoint-details.md",
    ".claude/references/decision-trigger-binding-details.md",
    ".claude/references/hook-architect-technical-reference.md",
    ".claude/references/hook-system-operations.md",
    ".claude/references/hook-system-reference.md",
    ".claude/references/hooks/BASH_EDIT_GUARD_HOOK.md",
    ".claude/references/hooks/HANDOFF_CLEANUP_IMPLEMENTATION.md",
    ".claude/references/hooks/IMPLEMENTATION-SUMMARY.md",
    ".claude/references/hooks/L10N_IMPLEMENTATION_SUMMARY.md",
    ".claude/references/hooks/L10N_SYNC_VERIFICATION_README.md",
    ".claude/references/hooks/PHASE_COMPLETION_GATE_HOOK.md",
    ".claude/references/package-import-language-mechanisms.md",
    ".claude/references/plugin-management.md",
    ".claude/references/pm-agent-observability.md",
    ".claude/references/power-asymmetry-rules.md",
    ".claude/references/problem-awareness-evaluation-examples.md",
    ".claude/references/quality-common-details.md",
    ".claude/references/quality-common.md",
    ".claude/references/reference-stability-rules.md",
    ".claude/references/task-splitting-strategies.md",
    ".claude/references/ticket-askuserquestion-templates.md",
    ".claude/references/ticket-id-conventions.md",
    ".claude/references/ui-layout-spec.md",
}

KNOWN_OVER_BUDGET_SKILLS: set = {
    "dart-style-guardian",
    "flutter-device-verification",
    "multi-session-orchestration",
    "version-release",
    "worktree",
}

RATCHET_MESSAGE = "新增超標：拆檔或改用語；已改善：自清單刪除"


def _load(filename: str):
    name = filename.replace("-", "_")
    spec = importlib.util.spec_from_file_location(name, HOOKS_DIR / f"{filename}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


schema_hook = _load("canonical-schema-consistency-check-hook")
index_hook = _load("error-patterns-index-consistency-check-hook")
term_hook = _load("skill-banned-term-scan-hook")
agent_hook = _load("agent-definition-standard-check-hook")
size_hook = _load("file-size-guardian-hook")
body_hook = _load("skill-body-size-check-hook")
exclusion_hook = _load("session-start-sync-exclusion-check-hook")
isolation_hook = _load("hook-dependency-isolation-check-hook")

from skill_residue_detector import blocking_only, scan_all  # noqa: E402


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


# canonical-schema


@MASTER_ONLY
def test_canonical_schema_has_no_drift():
    constants = (CLAUDE_DIR / schema_hook.CONSTANTS_PY).read_text(encoding="utf-8")
    assert schema_hook.extract_canonical_sections(constants)
    assert schema_hook.scan_schema_drifts(ROOT) == []


def test_canonical_schema_drift_is_detected(tmp_path):
    claude = tmp_path / ".claude"
    ignore = shutil.ignore_patterns(".venv", "__pycache__", ".pytest_cache")
    shutil.copytree(SKILLS_DIR / "ticket", claude / "skills" / "ticket", ignore=ignore)
    shutil.copytree(CLAUDE_DIR / "pm-rules", claude / "pm-rules")
    schema = claude / schema_hook.TICKET_BODY_SCHEMA_MD
    source = schema.read_text(encoding="utf-8")
    drifted = source.replace("| Exit Status", "| Exit State", 1)
    assert drifted != source
    schema.write_text(drifted, encoding="utf-8")

    labels = [d.label for d in schema_hook.scan_schema_drifts(tmp_path)]

    assert schema_hook.TICKET_BODY_SCHEMA_MD in labels


# error-patterns-index


def _index_report(claude_dir: Path) -> str:
    patterns = claude_dir / "error-patterns"
    dir_id_map = index_hook.collect_dir_id_map(patterns)
    counts = index_hook.collect_readme_id_counts(patterns / "INDEX.md")
    assert dir_id_map and counts
    registry, error = index_hook.parse_frozen_registry(
        claude_dir / "methodologies" / "error-pattern-numbering-methodology.md"
    )
    result = index_hook.compare(dir_id_map, set(counts), registry, counts)
    return index_hook.format_report(index_hook.select_model_actionable(result), error)


@MASTER_ONLY
@RELEASE_ONLY
def test_error_patterns_index_is_consistent():
    assert _index_report(CLAUDE_DIR) == ""


def test_error_patterns_unindexed_file_is_detected(tmp_path):
    shutil.copytree(CLAUDE_DIR / "error-patterns", tmp_path / "error-patterns")
    shutil.copytree(CLAUDE_DIR / "methodologies", tmp_path / "methodologies")
    _write(tmp_path / "error-patterns" / "implementation" / "IMP-9999-probe.md", "# probe\n")

    assert "IMP-9999" in _index_report(tmp_path)


# skill-banned-term-scan


def _term_hits(skills_dir: Path) -> set:
    result = term_hook.scan_skills_dir(skills_dir)
    return {(h.path.relative_to(skills_dir).as_posix(), h.term) for h in result.violations}


@MASTER_ONLY
@RELEASE_ONLY
def test_skill_banned_terms_match_known_hits():
    assert _term_hits(SKILLS_DIR) == KNOWN_TERM_HITS, RATCHET_MESSAGE


def test_skill_banned_term_is_detected(tmp_path):
    _write(tmp_path / "probe" / "SKILL.md", "這段代碼要改\n")

    assert _term_hits(tmp_path) == {("probe/SKILL.md", "代碼")}


# agent-definition-standard


@MASTER_ONLY
def test_agent_definitions_follow_standard():
    agents = CLAUDE_DIR / "agents"
    assert list(agents.glob("*.md"))
    result = agent_hook.scan_agents(agents)
    assert result["structure_violations"] == []
    assert result["content_warnings"] == []
    assert agent_hook.check_template_sections(agents / agent_hook.TEMPLATE_FILENAME) == []


def test_agent_definition_missing_sections_is_detected(tmp_path):
    _write(tmp_path / "probe-agent.md", "# probe\n\n## 允許產出\n")

    result = agent_hook.scan_agents(tmp_path)

    assert [v["name"] for v in result["structure_violations"]] == ["probe-agent.md"]


# file-size-guardian


def _oversized(root: Path) -> set:
    found = set()
    for config in size_hook.SCAN_CONFIG:
        _, criticals = size_hook.scan_directory(root, *config)
        found.update(Path(rel).as_posix() for rel, _, _ in criticals)
    return found


def _within_ceiling(total_tokens: int, root: Path) -> bool:
    history, _ = size_hook.load_budget_config(root)
    return total_tokens <= history[-1]


@MASTER_ONLY
@RELEASE_ONLY
def test_oversized_files_match_known_list():
    assert _oversized(ROOT) == KNOWN_OVERSIZED, RATCHET_MESSAGE


def test_oversized_file_is_detected(tmp_path):
    _write(tmp_path / ".claude" / "references" / "probe.md", "行\n" * 301)

    assert _oversized(tmp_path) == {".claude/references/probe.md"}


@MASTER_ONLY
@RELEASE_ONLY
def test_auto_load_total_within_ceiling():
    total, _ = size_hook.measure_auto_load_budget(ROOT)
    assert total > 0
    assert _within_ceiling(total, ROOT), f"常駐 {total} 超過 {size_hook.BUDGET_CONFIG_REL} 的上限"


def test_auto_load_over_ceiling_is_rejected():
    ceiling = size_hook.load_budget_config(ROOT)[0][-1]
    assert _within_ceiling(ceiling, ROOT)
    assert not _within_ceiling(ceiling + 1, ROOT)


@MASTER_ONLY
def test_auto_load_ceiling_only_decreases(capsys):
    assert (ROOT / size_hook.BUDGET_CONFIG_REL).is_file()
    history, _ = size_hook.load_budget_config(ROOT)
    assert capsys.readouterr().err == ""  # 設定檔壞掉時會退回較高的預設上限，視同失敗
    assert size_hook.check_ceiling_history(history) is None


def test_auto_load_ceiling_raise_is_rejected():
    reason = size_hook.check_ceiling_history([45_500, 34_000, 34_001])
    assert reason is not None and "34000" in reason and "34001" in reason


# skill-body-size-check


def _over_budget(skills_dir: Path) -> set:
    over_token, over_lines = body_hook.scan_skills(skills_dir)
    return {name for name, _ in over_token + over_lines}


@MASTER_ONLY
@RELEASE_ONLY
def test_over_budget_skills_match_known_list():
    assert _over_budget(SKILLS_DIR) == KNOWN_OVER_BUDGET_SKILLS, RATCHET_MESSAGE


def test_over_budget_skill_is_detected(tmp_path):
    _write(tmp_path / "probe" / "SKILL.md", "a\n" * 501)

    assert _over_budget(tmp_path) == {"probe"}


# session-start-sync-exclusion-check


@MASTER_ONLY
def test_sync_exclusion_covers_root_files_and_gitignore():
    assert exclusion_hook.scan_unexcluded_files(CLAUDE_DIR, _LOGGER) == []
    assert exclusion_hook.find_gitignore_drift(ROOT / ".gitignore") == []


def test_unexcluded_state_file_is_detected(tmp_path):
    _write(tmp_path / "probe-state.json", "{}\n")

    assert exclusion_hook.scan_unexcluded_files(tmp_path, _LOGGER) == ["probe-state.json"]


# skill-residue-check


@MASTER_ONLY
def test_skills_have_no_blocking_residue():
    assert SKILLS_DIR.is_dir()
    assert blocking_only(scan_all(SKILLS_DIR, ROOT)) == {}


def test_blocking_residue_is_detected(tmp_path):
    skills = tmp_path / ".claude" / "skills"
    _write(skills / "probe" / "SKILL.md", "執行 `python3 scripts/no_such_file.py`\n")

    assert list(blocking_only(scan_all(skills, tmp_path))) == ["probe"]


# hook-dependency-isolation-check


@MASTER_ONLY
def test_hook_dependency_isolation_is_consistent():
    settings = CLAUDE_DIR / "settings.json"
    assert isolation_hook.extract_registered_hook_paths(settings)
    issues = isolation_hook.scan_all(ROOT, _LOGGER)
    assert [(i.file_path, i.kind) for i in issues] == []


def test_undeclared_hook_dependency_is_detected(tmp_path):
    command = "python3 $CLAUDE_PROJECT_DIR/.claude/hooks/probe-hook.py"
    _write(tmp_path / ".claude" / "settings.json", json.dumps(
        {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}}))
    _write(tmp_path / ".claude" / "hooks" / "probe-hook.py", "#!/usr/bin/env python3\nimport yaml\n")

    issues = isolation_hook.scan_all(tmp_path, _LOGGER)

    assert [(i.file_path, i.kind) for i in issues] == [
        (".claude/hooks/probe-hook.py", "undeclared_or_uncovered_import")]

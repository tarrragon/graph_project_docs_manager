"""changelog-assemble.py 測試（3.9.0-W1-082.1）：片段合併、格式錯誤拒收、正向對照。"""

import importlib.util
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "changelog-assemble.py"
OLD_HEAD = "## [3.8.1] - 2026-12-09\n\n舊內容\n"


def _fragment(dirpath: Path, name: str, section: str, body: str) -> Path:
    path = dirpath / name
    path.write_text(f"區段: {section}\n\n{body}\n", encoding="utf-8")
    return path


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        check=True, capture_output=True, text=True,
    )


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A", "skills")
    _git(repo, "commit", "-q", "-m", message)


def _init_repo(tmp_path: Path) -> None:
    """建 git repo：skills 目錄內放一個檔，commit 並打 tag `v0`。"""
    skills = tmp_path / "skills"
    skills.mkdir(exist_ok=True)
    (skills / "README.md").write_text("skills\n", encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _commit(tmp_path, "init")
    _git(tmp_path, "tag", "v0")


def _run(tmp_path: Path, *extra: str):
    if not (tmp_path / ".git").exists():
        _init_repo(tmp_path)
    changelog = tmp_path / "CHANGELOG.md"
    if not changelog.exists():
        changelog.write_text(OLD_HEAD, encoding="utf-8")
    cmd = [
        sys.executable, str(SCRIPT),
        "--fragments-dir", str(tmp_path / "frags"),
        "--changelog", str(changelog),
        "--version", "3.9.0", "--date", "2026-12-20",
        "--since", "v0", "--skills-dir", str(tmp_path / "skills"), *extra,
    ]
    return subprocess.run(cmd, capture_output=True, text=True), changelog


def _frags(tmp_path: Path) -> Path:
    d = tmp_path / "frags"
    d.mkdir()
    return d


def test_same_section_fragments_merge_into_one_block(tmp_path):
    d = _frags(tmp_path)
    _fragment(d, "3.9.0-W1-001.md", "修正", "- 甲條目")
    _fragment(d, "3.9.0-W1-002.md", "修正", "- 乙條目")
    _fragment(d, "3.9.0-W1-003.md", "新增", "- 丙條目")
    result, changelog = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    text = changelog.read_text(encoding="utf-8")
    assert text.count("#### 修正") == 1
    assert text.index("甲條目") < text.index("乙條目") < text.index("#### 新增")
    assert text.index("## [3.9.0] - 2026-12-20") < text.index("## [3.8.1]")
    assert "舊內容" in text


def test_assembled_fragments_are_deleted(tmp_path):
    d = _frags(tmp_path)
    frag = _fragment(d, "3.9.0-W1-001.md", "收緊", "- 條目")
    (d / "README.md").write_text("說明", encoding="utf-8")
    result, _ = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert not frag.exists()
    assert (d / "README.md").exists()


def test_malformed_fragment_rejected_and_named(tmp_path):
    d = _frags(tmp_path)
    _fragment(d, "3.9.0-W1-001.md", "修正", "- 好條目")
    bad = d / "3.9.0-W1-002.md"
    bad.write_text("沒有區段標頭的內容\n", encoding="utf-8")
    result, changelog = _run(tmp_path)
    assert result.returncode != 0
    assert "3.9.0-W1-002.md" in result.stderr
    assert changelog.read_text(encoding="utf-8") == OLD_HEAD
    assert bad.exists()


def test_unknown_section_rejected(tmp_path):
    d = _frags(tmp_path)
    _fragment(d, "3.9.0-W1-009.md", "雜項", "- 條目")
    result, _ = _run(tmp_path)
    assert result.returncode != 0
    assert "3.9.0-W1-009.md" in result.stderr


def test_empty_body_rejected(tmp_path):
    d = _frags(tmp_path)
    _fragment(d, "3.9.0-W1-010.md", "新增", "")
    result, _ = _run(tmp_path)
    assert result.returncode != 0
    assert "3.9.0-W1-010.md" in result.stderr


def test_no_fragments_exits_nonzero(tmp_path):
    _frags(tmp_path)
    result, _ = _run(tmp_path)
    assert result.returncode != 0


def test_dry_run_changes_nothing(tmp_path):
    d = _frags(tmp_path)
    frag = _fragment(d, "3.9.0-W1-001.md", "修正", "- 條目")
    result, changelog = _run(tmp_path, "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "- 條目" in result.stdout
    assert frag.exists()
    assert changelog.read_text(encoding="utf-8") == OLD_HEAD


# 發版時一次取號（3.11.0-W1-821）


def _skill(tmp_path: Path, name: str, version: str = "1.2.3") -> Path:
    """帶套件的本專案格式 skill：全部版號住址各一。"""
    root = tmp_path / "skills" / name
    package = name.replace("-", "_")
    files = {
        "SKILL.md": f"---\nname: {name}\nmetadata:\n  version: {version}\n---\n\n"
                    f"# {name}\n\n**Version**: {version}\n",
        "CHANGELOG.md": f"# {name}\n\n說明行提到 `**Version**:`。\n\n**Version**: {version} — 舊條目\n",
        "pyproject.toml": f'[project]\nname = "{name}"\nversion = "{version}"\n',
        f"{package}/__init__.py": f'__version__ = "{version}"\n',
        ".claude-plugin/plugin.json": f'{{"name": "{name}", "version": "{version}"}}\n',
        "uv.lock": 'version = 1\n\n[[package]]\nname = "other"\nversion = "9.9.9"\n\n'
                   f'[[package]]\nname = "{name}"\nversion = "{version}"\n',
    }
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def _skill_fragment(dirpath: Path, name: str, header: str, body: str = "- 條目") -> Path:
    path = dirpath / name
    path.write_text(f"區段: 新增\n{header}\n\n{body}\n", encoding="utf-8")
    return path


def _snapshot(tmp_path: Path) -> dict[str, str]:
    return {
        p.relative_to(tmp_path).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(tmp_path.rglob("*"))
        if p.is_file() and ".git" not in p.parts
    }


def _baseline(tmp_path: Path, *names: str) -> None:
    for name in names:
        _skill(tmp_path, name)
    _init_repo(tmp_path)
    (tmp_path / "CHANGELOG.md").write_text(OLD_HEAD, encoding="utf-8")


def _edit(tmp_path: Path, name: str, text: str) -> None:
    (tmp_path / "skills" / name / "notes.md").write_text(text, encoding="utf-8")
    _commit(tmp_path, f"edit {name}")


def _upstream_bump(tmp_path: Path, name: str) -> None:
    _skill(tmp_path, name, "1.3.0")
    _commit(tmp_path, f"bump {name}")


def test_two_fragments_one_bump(tmp_path):
    _baseline(tmp_path, "demo-skill")
    _edit(tmp_path, "demo-skill", "改動")
    d = _frags(tmp_path)
    _skill_fragment(d, "a.md", "skill: demo-skill", "- 甲條目")
    _skill_fragment(d, "b.md", "skill: demo-skill\nskill-level: minor", "- 乙條目")
    result, _ = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    root = tmp_path / "skills" / "demo-skill"

    def read(rel: str) -> str:
        return (root / rel).read_text(encoding="utf-8")

    assert "  version: 1.3.0\n" in read("SKILL.md")
    assert "**Version**: 1.3.0\n" in read("SKILL.md")
    log = read("CHANGELOG.md")
    assert "**Version**: 1.3.0（2026-12-20）— 本版變更：\n\n- 甲條目\n- 乙條目\n\n**Version**: 1.2.3" in log
    assert log.count("**Version**: 1.3.0") == 1
    assert 'version = "1.3.0"' in read("pyproject.toml")
    assert '__version__ = "1.3.0"' in read("demo_skill/__init__.py")
    assert '"version": "1.3.0"' in read(".claude-plugin/plugin.json")
    assert 'name = "demo-skill"\nversion = "1.3.0"' in read("uv.lock")
    assert 'name = "other"\nversion = "9.9.9"' in read("uv.lock")
    assert not list(d.glob("*.md"))


def test_dry_run_prints_bump_and_writes_nothing(tmp_path):
    _baseline(tmp_path, "demo-skill")
    _skill_fragment(_frags(tmp_path), "a.md", "skill: demo-skill")
    before = _snapshot(tmp_path)
    result, _ = _run(tmp_path, "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "skill demo-skill: 1.2.3 -> 1.2.4" in result.stdout
    assert _snapshot(tmp_path) == before


def test_uncovered_skill_blocks_and_writes_nothing(tmp_path):
    _baseline(tmp_path, "demo-skill", "lost-skill")
    _edit(tmp_path, "lost-skill", "沒有片段標明")
    _skill_fragment(_frags(tmp_path), "a.md", "skill: demo-skill")
    before = _snapshot(tmp_path)
    result, _ = _run(tmp_path)
    assert result.returncode == 1
    assert "lost-skill" in result.stderr
    assert _snapshot(tmp_path) == before


def test_upstream_bumped_skill_is_skipped(tmp_path):
    _baseline(tmp_path, "demo-skill")
    _upstream_bump(tmp_path, "demo-skill")
    _fragment(_frags(tmp_path), "a.md", "修正", "- 條目")
    result, _ = _run(tmp_path)
    assert result.returncode == 0, result.stderr


def test_changed_after_upstream_bump_is_listed(tmp_path):
    _baseline(tmp_path, "demo-skill")
    _upstream_bump(tmp_path, "demo-skill")
    _edit(tmp_path, "demo-skill", "收入後又改")
    _fragment(_frags(tmp_path), "a.md", "修正", "- 條目")
    result, _ = _run(tmp_path)
    assert result.returncode == 1
    assert "demo-skill" in result.stderr


def test_deleted_and_external_skills_are_not_listed(tmp_path):
    _skill(tmp_path, "gone-skill")
    external = tmp_path / "skills" / "external-skill"
    external.mkdir(parents=True)
    (external / "SKILL.md").write_text("---\nversion: 1.0.0\n---\n", encoding="utf-8")
    _init_repo(tmp_path)
    shutil.rmtree(tmp_path / "skills" / "gone-skill")
    (external / "notes.md").write_text("改動", encoding="utf-8")
    _commit(tmp_path, "delete and edit")
    _fragment(_frags(tmp_path), "a.md", "修正", "- 條目")
    result, _ = _run(tmp_path)
    assert result.returncode == 0, result.stderr


def test_bad_since_exits_one_and_writes_nothing(tmp_path):
    _baseline(tmp_path)
    _fragment(_frags(tmp_path), "a.md", "修正", "- 條目")
    before = _snapshot(tmp_path)
    result, _ = _run(tmp_path, "--since", "no-such-tag")
    assert result.returncode == 1
    assert "no-such-tag" in result.stderr
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("header", [
    "skill: no-such-skill",
    "skill: demo-skill\nskill-level: huge",
    "skill-level: minor",
])
def test_invalid_skill_header_exits_one_and_writes_nothing(tmp_path, header):
    _baseline(tmp_path, "demo-skill")
    d = _frags(tmp_path)
    _skill_fragment(d, "a.md", "skill: demo-skill")
    _skill_fragment(d, "bad.md", header)
    before = _snapshot(tmp_path)
    result, _ = _run(tmp_path)
    assert result.returncode == 1
    assert result.stderr.strip()
    assert "Traceback" not in result.stderr
    assert _snapshot(tmp_path) == before


# 片段正文格式檢查：首行列表項與專案票號


@pytest.mark.parametrize("content", [
    "區段: 修正\n\n散文條目\n",
    "區段: 修正\n散文條目\n",
    "區段: 修正\n\n-條目\n",
])
def test_body_not_starting_with_list_item_rejected(tmp_path, content):
    frag = _frags(tmp_path) / "prose.md"
    frag.write_text(content, encoding="utf-8")
    result, changelog = _run(tmp_path)
    assert result.returncode == 1
    assert "prose.md" in result.stderr
    assert "正文首行須以 `- ` 開頭" in result.stderr
    assert changelog.read_text(encoding="utf-8") == OLD_HEAD
    assert frag.read_text(encoding="utf-8") == content


NEW_ID = "K7" + "M-0042"  # 新格式票號由片段組裝


@pytest.mark.parametrize("body, ticket_id", [
    (f"- 分支 feat-{NEW_ID}", NEW_ID),
    (f"- 目錄 {NEW_ID}_x", NEW_ID),
    (f"- 分支 line/L92-{NEW_ID}", NEW_ID),
    (f"- 目錄 {NEW_ID}.1_x", f"{NEW_ID}.1"),
    ("- 見 1.2.3-W4-005", "1.2.3-W4-005"),
    ("- 見 1.2.3-W4-005.1", "1.2.3-W4-005.1"),
    ("- 承W4-005修正", "W4-005"),
    # 新格式由片段組裝，避免原始碼出現完整票號
    ("- 見 " + "-".join(["K7M", "0042"]), "-".join(["K7M", "0042"])),
    ("- 見 " + "-".join(["K7M", "0042.1"]), "-".join(["K7M", "0042.1"])),
])
def test_ticket_id_in_body_rejected_and_listed(tmp_path, body, ticket_id):
    frag = _fragment(_frags(tmp_path), "a.md", "修正", body)
    result, changelog = _run(tmp_path)
    assert result.returncode == 1
    assert "a.md" in result.stderr
    assert ticket_id in result.stderr
    assert changelog.read_text(encoding="utf-8") == OLD_HEAD
    assert frag.exists()


def test_both_violations_share_one_message(tmp_path):
    _fragment(_frags(tmp_path), "a.md", "修正", "散文 W4-005")
    result, _ = _run(tmp_path)
    assert result.returncode == 1
    line = next(x for x in result.stderr.splitlines() if x.startswith("a.md:"))
    assert re.search(r"開頭.*；.*W4-005", line)


def test_allow_ticket_id_applies_only_to_named_fragments(tmp_path):
    d = _frags(tmp_path)
    _fragment(d, "a.md", "修正", "- 甲 W4-005")
    _fragment(d, "b.md", "修正", "- 乙 W4-006")
    result, _ = _run(tmp_path, "--allow-ticket-id", "a.md")
    assert result.returncode == 1
    assert "b.md:" in result.stderr
    assert "a.md:" not in result.stderr
    assert "已略過票號檢查：a.md" in result.stderr

    result, changelog = _run(
        tmp_path, "--allow-ticket-id", "a.md", "--allow-ticket-id", "b.md",
        "--allow-ticket-id", "no-such.md",
    )
    assert result.returncode == 0, result.stderr
    assert "- 甲 W4-005" in changelog.read_text(encoding="utf-8")


def test_allow_ticket_id_does_not_skip_list_item_check(tmp_path):
    _fragment(_frags(tmp_path), "a.md", "修正", "散文 W4-005")
    result, _ = _run(tmp_path, "--allow-ticket-id", "a.md")
    assert result.returncode == 1
    assert "正文首行須以 `- ` 開頭" in result.stderr


def test_issue_references_are_not_ticket_ids(tmp_path):
    _fragment(_frags(tmp_path), "a.md", "修正", "- 修 tarrragon/claude#12 與 #34")
    result, _ = _run(tmp_path)
    assert result.returncode == 0, result.stderr


def test_model_numbers_are_not_ticket_ids(tmp_path):
    _fragment(_frags(tmp_path), "a.md", "修正", "- 支援 RTX-4090、x-GPT-4000、ISO-8859-1、SHA-2560")
    result, _ = _run(tmp_path)
    assert result.returncode == 0, result.stderr


def test_qualified_multiline_fragment_is_rendered_verbatim(tmp_path):
    body = "- **甲**：第一項\n\n  縮排段落。\n\n  ```\n  code\n\n  - 內層\n  ```\n- **乙**：第二項"
    _fragment(_frags(tmp_path), "a.md", "修正", body)
    result, _ = _run(tmp_path, "--dry-run")
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "## [3.9.0] - 2026-12-20\n\n### 對 consumer 的影響\n\n#### 修正\n" + body + "\n\n"
    )


# 組裝後重跑被進號 skill 的套件（以替換 _run_suite 執行，不實跑任何套件）


def _load_script():
    spec = importlib.util.spec_from_file_location("changelog_assemble", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _layout(root: Path, *names: str, tested: tuple[str, ...] = ()) -> Path:
    """`.claude/` 佈局的拋棄式 repo；tested 內的 skill 帶 pytest 套件。回傳片段目錄。"""
    claude = root / ".claude"
    for name in names:
        skill = _skill(claude, name)
        if name in tested:
            (skill / "tests").mkdir()
            (skill / "tests" / "test_x.py").write_text("", encoding="utf-8")
    claude.mkdir(exist_ok=True)
    (claude / "CHANGELOG.md").write_text(OLD_HEAD, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    _git(root, "tag", "v0")
    return _frags(root)


def _main(monkeypatch, root: Path, codes: dict[str, int], *extra: str, module=None):
    """執行 main()；codes 以 skill 名指定套件結束碼，未指定者為 0。回傳 (結束碼, 呼叫紀錄)。"""
    module = module or _load_script()
    calls: list[list[str]] = []

    def runner(command, cwd):
        calls.append(command)
        assert cwd == root.resolve()
        return next((c for n, c in codes.items() if f".claude/skills/{n}" in command), 0)

    monkeypatch.setattr(module, "_run_suite", runner)
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT), "--version", "3.9.0", "--date", "2026-12-20", "--since", "v0",
        "--fragments-dir", str(root / "frags"),
        "--changelog", str(root / ".claude" / "CHANGELOG.md"),
        "--skills-dir", str(root / ".claude" / "skills"), *extra,
    ])
    return module.main(), calls


def _pytest_rerun_command(name: str) -> str:
    """有 pyproject 的 skill 套件，失敗時印出的重跑命令。"""
    return (
        "uv run --no-project .claude/scripts/run-with-timeout.py 3600 -- "
        + shlex.join(["uv", "--directory", f".claude/skills/{name}", "run", "pytest"])
    )


def test_red_suite_blocks_after_assembly(tmp_path, monkeypatch, capsys):
    frags = _layout(tmp_path, "demo", "plain", tested=("demo",))
    _skill_fragment(frags, "a.md", "skill: demo, plain")
    code, calls = _main(monkeypatch, tmp_path, {"demo": 1})
    out = capsys.readouterr()
    assert code == 1
    assert len(calls) == 1
    assert "不要推送" in out.err
    assert "demo：結束碼 1" in out.err
    assert _pytest_rerun_command("demo") in out.err
    assert "skill plain：沒有測試套件，不重跑" in out.out
    assert "## [3.9.0]" in (tmp_path / ".claude" / "CHANGELOG.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("suite_code, note", [(124, "逾時"), (125, "測試沒有執行"), (127, "")])
def test_timeout_and_slot_wait_count_as_failure(tmp_path, monkeypatch, capsys, suite_code, note):
    _skill_fragment(_layout(tmp_path, "demo", tested=("demo",)), "a.md", "skill: demo")
    code, _ = _main(monkeypatch, tmp_path, {"demo": suite_code})
    err = capsys.readouterr().err
    assert code == 1
    assert f"demo：結束碼 {suite_code}" in err
    assert note in err


def test_green_suite_exits_zero(tmp_path, monkeypatch):
    _skill_fragment(_layout(tmp_path, "demo", tested=("demo",)), "a.md", "skill: demo")
    code, calls = _main(monkeypatch, tmp_path, {})
    assert code == 0
    assert len(calls) == 1


def test_no_tagged_skill_runs_no_suite(tmp_path, monkeypatch, capsys):
    _fragment(_layout(tmp_path, "demo", tested=("demo",)), "a.md", "修正", "- 條目")
    code, calls = _main(monkeypatch, tmp_path, {})
    assert code == 0
    assert calls == []
    assert "沒有片段標明 skill，不重跑套件" in capsys.readouterr().out


def test_dry_run_runs_no_suite(tmp_path, monkeypatch):
    _skill_fragment(_layout(tmp_path, "demo", tested=("demo",)), "a.md", "skill: demo")
    code, calls = _main(monkeypatch, tmp_path, {"demo": 1}, "--dry-run")
    assert code == 0
    assert calls == []


def test_unreadable_suite_mapping_writes_nothing(tmp_path, monkeypatch, capsys):
    _skill_fragment(_layout(tmp_path, "demo", tested=("demo",)), "a.md", "skill: demo")
    module = _load_script()

    def unreadable():
        raise ImportError("no merge_gate")

    monkeypatch.setattr(module, "_load_merge_gate", unreadable, raising=False)
    before = _snapshot(tmp_path)
    code, calls = _main(monkeypatch, tmp_path, {}, module=module)
    assert code == 1
    assert calls == []
    assert "未組裝：no merge_gate" in capsys.readouterr().err
    assert _snapshot(tmp_path) == before


def test_every_failure_is_listed(tmp_path, monkeypatch, capsys):
    names = ("one", "three", "two")
    _skill_fragment(_layout(tmp_path, *names, tested=names), "a.md", "skill: one, two, three")
    code, calls = _main(monkeypatch, tmp_path, {"one": 1, "two": 1})
    err = capsys.readouterr().err
    assert code == 1
    assert len(calls) == 3
    assert "one：結束碼 1" in err and "two：結束碼 1" in err
    assert "three：" not in err


def test_real_mapping_uses_plugin_test_for_line_board():
    root = SCRIPT.parents[2]
    runs = _load_script().plan_suites(root, ["line-board", "skill-sync", "teaching-sync"])
    commands = {r.skill: r.command for r in runs}
    assert commands["line-board"] == ["claude", "plugin", "test", ".claude/skills/line-board"]
    assert commands["skill-sync"] == ["uv", "--directory", ".claude/skills/skill-sync", "run", "pytest"]
    assert commands["teaching-sync"][:3] == ["uv", "--directory", ".claude/hooks"]
    assert commands["teaching-sync"][-1] == "../skills/teaching-sync/tests"

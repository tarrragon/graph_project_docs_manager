"""master_resume_hint.py 測試。

子行程測試（HOME 與 CLAUDE_PROJECT_DIR 指向 tmp）驗整支 hook 的輸出；
模組測試（importlib 載入、monkeypatch 行程查詢）驗名稱解析的兩條路徑與優先序。

正向：名稱為「主控」且 source 為 clear／compact 時輸出 additionalContext。
E2 對照：名稱不是「主控」、source 為 startup／resume、找不到 session 檔、
路徑 1 比對到非主控而祖先檔為主控、同 id 舊檔的行程已結束時，都不輸出。
"""
import importlib.util
import json
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "master_resume_hint.py"
SESSION_ID = "c1c1c1c1-0000-4000-8000-000000000000"
# pid 1 必定存在；session 檔不寫 procStart 時存活判定只看 pid 存在
LIVE_PID = 1


def load_module():
    spec = importlib.util.spec_from_file_location("master_resume_hint", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_session(home: Path, file_stem: str, name: str, session_id: str, pid: int = LIVE_PID, **extra) -> None:
    directory = home / ".claude" / "sessions"
    directory.mkdir(parents=True, exist_ok=True)
    record = {"pid": pid, "name": name, "sessionId": session_id, **extra}
    (directory / f"{file_stem}.json").write_text(json.dumps(record), encoding="utf-8")


def write_config(project: Path, *tickets: str) -> None:
    """建 active 版本與帶 coordination: true 的進行中票；不給票號時用單一預設票。"""
    (project / "docs").mkdir(parents=True, exist_ok=True)
    (project / "docs" / "todolist.yaml").write_text(
        'versions:\n  - version: "0.5.0"\n    status: "active"\n    worklog: "docs/work-logs/v0.5.0/"\n',
        encoding="utf-8",
    )
    directory = project / "docs" / "work-logs" / "v0.5.0" / "tickets"
    directory.mkdir(parents=True, exist_ok=True)
    for ticket in tickets or ("0.5.0-W1-349",):
        (directory / f"{ticket}.md").write_text(
            f"---\nid: {ticket}\nstatus: in_progress\ncoordination: true\n---\n", encoding="utf-8"
        )


def env_for(tmp_path: Path) -> dict:
    # HOOK_TEST_ISOLATION：日誌目錄經 hook_logging 解析，pytest 在 linked worktree 內執行時
    # 會繞過 CLAUDE_PROJECT_DIR；此旗標讓解析採 tmp 專案根
    return {
        "HOME": str(tmp_path / "home"),
        "CLAUDE_PROJECT_DIR": str(tmp_path / "project"),
        "HOOK_TEST_ISOLATION": "1",
        "PATH": "/usr/bin:/bin",
    }


def run(tmp_path: Path, source: str, session_id: str = SESSION_ID, stdin: str | None = None) -> subprocess.CompletedProcess:
    payload = stdin if stdin is not None else json.dumps({"source": source, "session_id": session_id})
    return subprocess.run([sys.executable, str(SCRIPT)], input=payload, capture_output=True, text=True, env=env_for(tmp_path), timeout=30)


def context_of(result: subprocess.CompletedProcess) -> str:
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]


# ---- 子行程：整支 hook 的輸出 ----


@pytest.mark.parametrize("source", ["clear", "compact"])
def test_master_after_clear_or_compact_gets_hint(tmp_path, source):
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    text = context_of(run(tmp_path, source))
    assert f"剛經過 /{source}" in text
    assert "mcp__line-board__line_status" in text
    assert "0.5.0-W1-349" in text
    assert "line-continuity.md §4" in text


@pytest.mark.parametrize("source", ["startup", "resume"])
def test_master_on_startup_or_resume_gets_nothing(tmp_path, source):
    """E2 對照：同一個「主控」session 檔，只換 source，輸出必須為空。"""
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    result = run(tmp_path, source)
    assert result.returncode == 0
    assert result.stdout == ""


def test_other_name_gets_nothing(tmp_path):
    """E2 對照：source=clear 不變，名稱不是「主控」時不提示。"""
    write_session(tmp_path / "home", "999", "看板工具", SESSION_ID)
    write_config(tmp_path / "project")
    result = run(tmp_path, "clear")
    assert result.returncode == 0
    assert result.stdout == ""


def test_no_session_file_gets_nothing(tmp_path):
    write_config(tmp_path / "project")
    result = run(tmp_path, "clear")
    assert result.returncode == 0
    assert result.stdout == ""


def test_dead_process_file_with_same_session_id_is_ignored(tmp_path):
    """E2 對照：同 id 的「主控」檔屬於已結束行程（procStart 不符），不得採用。"""
    write_session(tmp_path / "home", "999", "主控", SESSION_ID, procStart="Mon Jan  1 00:00:00 1990")
    write_config(tmp_path / "project")
    result = run(tmp_path, "clear")
    assert result.returncode == 0
    assert result.stdout == ""


def test_zero_tickets_still_hints_and_says_so(tmp_path):
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    for ticket in (tmp_path / "project/docs/work-logs/v0.5.0/tickets").glob("*.md"):
        ticket.unlink()
    text = context_of(run(tmp_path, "clear"))
    assert "找不到協調票，成因：active 與 planned 版本裡都沒有標記 coordination: true 的進行中票" in text
    assert "規劃期預設單一線，不詢問用戶" in text
    assert "發版後回饋檢查" not in text
    assert "mcp__line-board__line_status" in text


def test_no_active_version_defaults_to_single_line_and_says_cause(tmp_path):
    """沒有 active 版本（上一版完成、下一版 planned）時，提示寫明成因並預設單一線。"""
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    todolist = tmp_path / "project" / "docs" / "todolist.yaml"
    todolist.write_text(todolist.read_text(encoding="utf-8").replace('"active"', '"planned"'), encoding="utf-8")
    for ticket in (tmp_path / "project/docs/work-logs/v0.5.0/tickets").glob("*.md"):
        ticket.unlink()
    text = context_of(run(tmp_path, "clear"))
    assert "todolist 沒有 active 版本" in text
    assert "規劃期預設單一線，不詢問用戶" in text
    assert "把〈主控接續〉段寫進當前處理的票" in text


def step2_of(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("2. "))


def test_planned_ticket_in_version_gap_keeps_feedback_reminder(tmp_path):
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    todolist = tmp_path / "project" / "docs" / "todolist.yaml"
    todolist.write_text(todolist.read_text(encoding="utf-8").replace('"active"', '"planned"'), encoding="utf-8")
    text = context_of(run(tmp_path, "clear"))
    step2 = step2_of(text)
    assert "ticket track full 0.5.0-W1-349" in step2
    assert "（登記在 planned 版本）" in step2
    assert "發版後回饋檢查" in step2
    assert "AskUserQuestion" not in text


def test_planned_ticket_during_patch_has_no_feedback_reminder(tmp_path):
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    todolist = tmp_path / "project" / "docs" / "todolist.yaml"
    todolist.write_text(
        todolist.read_text(encoding="utf-8").replace('"active"', '"planned"')
        + '  - version: "0.4.1"\n    status: "active"\n    worklog: "docs/work-logs/v0.4.1/"\n',
        encoding="utf-8",
    )
    step2 = step2_of(context_of(run(tmp_path, "clear")))
    assert "0.5.0-W1-349（登記在 planned 版本）" in step2
    assert "發版後回饋檢查" not in step2


def test_active_ticket_step_is_unchanged(tmp_path):
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    assert step2_of(context_of(run(tmp_path, "clear"))) == (
        "2. 讀協調票 0.5.0-W1-349 的 ## Solution 最後幾段（ticket track full 0.5.0-W1-349），"
        "找出前一個主控最後處理的事項與待辦"
    )


def _set_scope(project: Path, scope: str) -> None:
    todolist = project / "docs" / "todolist.yaml"
    text = todolist.read_text(encoding="utf-8")
    todolist.write_text(text.replace("    worklog:", f"    scope: {scope}\n    worklog:"), encoding="utf-8")


@pytest.mark.parametrize("scope,has_plan_table,place", [
    ("frozen", True, "在新建的協調票寫"),
    ("open", False, "在當前處理的票寫"),
])
def test_none_text_depends_on_frozen_scope(tmp_path, scope, has_plan_table, place):
    """E1：同一 fixture 只換 scope，已凍結列計畫表請用戶確認，未凍結預設單一線、不發問。"""
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    _set_scope(tmp_path / "project", scope)
    for ticket in (tmp_path / "project/docs/work-logs/v0.5.0/tickets").glob("*.md"):
        ticket.unlink()
    text = context_of(run(tmp_path, "clear"))
    assert ("列多線開線計畫表請用戶確認" in text) is has_plan_table
    assert ("不詢問用戶" in text) is not has_plan_table
    assert place in text
    assert "AskUserQuestion" not in text


def test_frozen_scope_of_inactive_version_is_ignored(tmp_path, mod):
    """已完成版本的 scope: frozen 不算本版已凍結；對照：同一欄在 active 版本時為真。"""
    write_config(tmp_path / "project")
    todolist = tmp_path / "project" / "docs" / "todolist.yaml"
    active = todolist.read_text(encoding="utf-8")
    done = '  - version: "0.4.0"\n    status: "completed"\n    scope: frozen\n'
    todolist.write_text(active.replace("versions:\n", "versions:\n" + done), encoding="utf-8")
    assert mod.is_active_scope_frozen(tmp_path / "project") is False
    _set_scope(tmp_path / "project", "frozen")
    assert mod.is_active_scope_frozen(tmp_path / "project") is True


@pytest.mark.parametrize("has_active", [True, False])
def test_none_record_step_writes_to_current_ticket(tmp_path, has_active):
    """正向對照：沒有協調票且未凍結時，第 3 步不得寫「在協調票追加」。"""
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    for ticket in (tmp_path / "project/docs/work-logs/v0.5.0/tickets").glob("*.md"):
        ticket.unlink()
    if not has_active:
        todolist = tmp_path / "project" / "docs" / "todolist.yaml"
        todolist.write_text(todolist.read_text(encoding="utf-8").replace('"active"', '"planned"'), encoding="utf-8")
    text = context_of(run(tmp_path, "clear"))
    step3 = next(line for line in text.splitlines() if line.startswith("3. "))
    assert "在協調票追加" not in step3
    assert "在當前處理的票寫" in step3
    assert "〈主控接續（clear，@now@）〉段" in step3


def test_record_step_with_ticket_is_unchanged(tmp_path):
    """有協調票時第 3 步與修改前逐字相同。"""
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    text = context_of(run(tmp_path, "compact"))
    assert (
        "3. 依 .claude/skills/multi-session-orchestration/references/line-continuity.md §4 "
        "在協調票追加〈主控接續（compact，@now@）〉段、推送，並先向用戶回報各線狀態與下一步"
    ) in text


def test_feedback_check_reminder_only_in_version_gap(mod):
    """E1：同一函式傳 has_active 兩值，只有沒有 active 版本（版本空窗）時提醒回饋檢查；
    有 active 版本時文字與加入提醒前逐字相同。"""
    gap = mod.none_step(False)
    active = mod.none_step(True)
    assert gap != active
    assert ".claude/skills/framework-issue/scripts/feedback.py" in gap
    assert "發版後回饋檢查" in gap
    assert "version-release start --version <下一版>" in gap
    assert "planned 版本裡也沒有標記 coordination: true 的進行中票" in gap
    assert "feedback.py" not in active and "發版後回饋檢查" not in active
    assert active == (
        "2. 找不到協調票，成因：active 與 planned 版本裡都沒有標記 coordination: true 的進行中票。"
        "規劃期預設單一線，不詢問用戶：把〈主控接續〉段寫進當前處理的票，下次接續先讀該票；"
        "凍結後再列多線開線計畫表"
        "（.claude/skills/multi-session-orchestration/references/line-continuity.md §3）"
    )


def test_unresolvable_still_hints(tmp_path):
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    assert "協調票解析失敗" in context_of(run(tmp_path, "clear"))


def test_multiple_tickets_lists_candidates_for_user(tmp_path):
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project", "0.5.0-W1-349", "0.5.0-W1-350")
    text = context_of(run(tmp_path, "clear"))
    assert "0.5.0-W1-349" in text and "0.5.0-W1-350" in text
    assert "請用戶裁定" in text
    assert "ticket track full" not in text


def test_log_lands_in_main_repo_when_run_in_linked_worktree(tmp_path):
    """linked worktree 內（不設 HOOK_TEST_ISOLATION）日誌寫入主 repo，worktree 自己不建 hook-logs。"""
    main, wt = tmp_path / "main", tmp_path / "wt"
    main.mkdir()
    git = ["git", "-C", str(main)]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "-c", "user.email=t@e.x", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "i"], check=True)
    subprocess.run([*git, "worktree", "add", "-q", str(wt), "-b", "wt-branch"], check=True)
    env = {"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"}
    result = subprocess.run(
        [sys.executable, str(SCRIPT)], input="not json", capture_output=True, text=True,
        env=env, cwd=str(wt), timeout=30,
    )
    assert result.returncode == 0
    log = main.resolve() / ".claude" / "hook-logs" / "master-resume-hint" / "hook.log"
    assert "Traceback" in log.read_text(encoding="utf-8")
    assert not (wt / ".claude" / "hook-logs").exists()


def _linked_worktree_with_main_config(tmp_path):
    """MAIN 寫協調設定與 todolist，WT 不寫。"""
    main, wt = (tmp_path / "main").resolve(), tmp_path / "wt"
    main.mkdir()
    git = ["git", "-C", str(main), "-c", "user.email=t@e.x", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "i"], check=True)
    subprocess.run([*git, "worktree", "add", "-q", str(wt), "-b", "wt-branch"], check=True)
    write_config(main, "0.5.0-W1-349")
    return wt.resolve()


def _run_in_worktree(wt: Path, tmp_path: Path, isolation: bool) -> subprocess.CompletedProcess:
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    env = {"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"}
    if isolation:
        env["HOOK_TEST_ISOLATION"] = "1"
    return subprocess.run(
        [sys.executable, str(SCRIPT)], input=json.dumps({"source": "clear", "session_id": SESSION_ID}),
        capture_output=True, text=True, env=env, cwd=str(wt), timeout=30,
    )


def test_linked_worktree_hint_reads_main_coordination_ticket(tmp_path):
    wt = _linked_worktree_with_main_config(tmp_path)
    assert "0.5.0-W1-349" in context_of(_run_in_worktree(wt, tmp_path, isolation=False))


def test_linked_worktree_e1_isolation_reads_worktree_plane(tmp_path):
    wt = _linked_worktree_with_main_config(tmp_path)
    assert "0.5.0-W1-349" not in context_of(_run_in_worktree(wt, tmp_path, isolation=True))


def test_linked_worktree_e1_identity_old_code_misses_main_config(tmp_path, monkeypatch):
    """E1：lib.hook_base.get_shared_state_root 換成恆等函式（等於舊碼）後讀不到 MAIN 協調設定。"""
    wt = _linked_worktree_with_main_config(tmp_path)
    monkeypatch.chdir(wt)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(wt))
    monkeypatch.delenv("HOOK_TEST_ISOLATION", raising=False)
    module = load_module()
    assert "0.5.0-W1-349" in str(module.coordination_ticket(module.state_dir()))
    import lib.hook_base as hook_base

    monkeypatch.setattr(hook_base, "get_shared_state_root", lambda r=None: r)
    assert "0.5.0-W1-349" not in str(module.coordination_ticket(module.state_dir()))


def test_invalid_stdin_does_not_block_and_logs_traceback(tmp_path):
    result = run(tmp_path, "clear", stdin="not json")
    assert result.returncode == 0
    assert result.stdout == ""
    assert "[master-resume-hint] error" in result.stderr
    log = (tmp_path / "project" / ".claude" / "hook-logs" / "master-resume-hint" / "hook.log").read_text(encoding="utf-8")
    assert "Traceback" in log


# ---- 模組：名稱解析的兩條路徑與優先序 ----


@pytest.fixture
def mod(tmp_path, monkeypatch):
    module = load_module()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "project"))
    return module


def fake_chain(monkeypatch, mod, start: int, chain: dict[int, tuple[str, int]]) -> None:
    """chain：pid → (執行檔名, 父 pid)；os.getppid() 回傳 start。"""
    monkeypatch.setattr(mod.os, "getppid", lambda: start)
    monkeypatch.setattr(mod, "process_comm", lambda pid: chain.get(pid, ("", 0))[0])
    monkeypatch.setattr(mod, "parent_pid", lambda pid: chain.get(pid, ("", None))[1])
    monkeypatch.setattr(mod, "is_alive_session", lambda data: True)


def test_ancestor_path_reads_nearest_claude_through_wrappers(tmp_path, monkeypatch, mod):
    """/clear 後檔內 sessionId 仍是舊的：沿 python → uv → sh → claude 找到 claude 祖先的檔。"""
    write_session(tmp_path / "home", "400", "主控", "old-id", pid=400)
    fake_chain(monkeypatch, mod, 100, {100: ("uv", 200), 200: ("/bin/sh", 400), 400: ("claude", 1)})
    assert mod.session_name(SESSION_ID) == "主控"


def test_ancestor_path_stops_at_first_claude(tmp_path, monkeypatch, mod):
    """E2 對照：最近的 claude 祖先沒有檔時停手，不得走到外層另一個 claude（主控以 claude -p 開的子 session）。"""
    write_session(tmp_path / "home", "900", "主控", "outer-id", pid=900)
    fake_chain(monkeypatch, mod, 100, {100: ("uv", 400), 400: ("claude", 800), 800: ("zsh", 900), 900: ("claude", 1)})
    assert mod.session_name(SESSION_ID) is None


def test_session_id_path_takes_priority_over_ancestor(tmp_path, monkeypatch, mod):
    """E2 對照：路徑 1 比對到非主控時，即使祖先檔名為主控也不採用（兩路徑不得取聯集或對調）。"""
    write_session(tmp_path / "home", "300", "看板工具", SESSION_ID, pid=300)
    write_session(tmp_path / "home", "400", "主控", "old-id", pid=400)
    fake_chain(monkeypatch, mod, 100, {100: ("claude", 1)})
    monkeypatch.setattr(mod.os, "getppid", lambda: 400)
    monkeypatch.setattr(mod, "process_comm", lambda pid: "claude")
    assert mod.session_name(SESSION_ID) == "看板工具"


def test_is_alive_session_compares_proc_start(monkeypatch, mod):
    monkeypatch.setattr(mod, "ps_field", lambda pid, field: "Sat Oct 31  06:58:39 2026")
    assert mod.is_alive_session({"pid": 5, "procStart": "Sat Oct 31 06:58:39 2026"})
    assert not mod.is_alive_session({"pid": 5, "procStart": "Fri Oct 30 06:58:39 2026"})
    monkeypatch.setattr(mod, "ps_field", lambda pid, field: None)
    assert not mod.is_alive_session({"pid": 5, "procStart": "Sat Oct 31 06:58:39 2026"})


# ---- 框架 issue 的新回報（假的 feedback.py，不連網路） ----

CHECKED_AT = "2026-12-01T00:00:00+00:00"
FEEDBACK_MARK = "框架 issue"

FAKE_FEEDBACK = """import json, pathlib, sys, time
here = pathlib.Path(__file__).parent
log = here / "argv.json"
calls = json.loads(log.read_text()) if log.exists() else []
log.write_text(json.dumps(calls + [sys.argv[1:]]))
spec = json.loads((here / "spec.json").read_text(encoding="utf-8"))
time.sleep(spec["sleep"])
sys.stderr.write(spec["stderr"])
sys.stdout.write(spec["stdout"])
sys.exit(spec["rc"])
"""


def feedback_row(number: int, category: str = "新開", observers: tuple = ()) -> dict:
    return {"number": number, "category": category, "observers": list(observers)}


def write_fake_feedback(project: Path, rows=(), *, stdout=None, stderr="", rc=0, sleep=0, state=True) -> None:
    scripts = project / ".claude" / "skills" / "framework-issue" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "feedback.py").write_text(FAKE_FEEDBACK, encoding="utf-8")
    spec = {
        "stdout": json.dumps({"issues": list(rows)}) if stdout is None else stdout,
        "stderr": stderr,
        "rc": rc,
        "sleep": sleep,
    }
    (scripts / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    if state:
        (project / "docs").mkdir(parents=True, exist_ok=True)
        (project / "docs" / "framework-feedback-check.json").write_text(
            json.dumps({"checked_at": CHECKED_AT}), encoding="utf-8"
        )


def feedback_calls(project: Path) -> list:
    log = project / ".claude" / "skills" / "framework-issue" / "scripts" / "argv.json"
    return json.loads(log.read_text()) if log.exists() else []


def since_of(call: list) -> datetime:
    return datetime.fromisoformat(call[call.index("--since") + 1])


def notice_file(project: Path) -> Path:
    return project / ".claude" / "hook-logs" / "master-resume-hint" / "feedback-notice.json"


def hint_for(tmp_path: Path, rows=(), **fake) -> str:
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    write_fake_feedback(tmp_path / "project", rows, **fake)
    return context_of(run(tmp_path, "compact"))


def test_new_feedback_is_listed_and_second_run_uses_later_since(tmp_path):
    rows = [
        feedback_row(11),
        feedback_row(12, "新觀測", ("other-project-主控",)),
        feedback_row(13, "未標記留言"),
    ]
    project = tmp_path / "project"
    text = hint_for(tmp_path, rows)
    step4 = next(line for line in text.splitlines() if line.startswith("4. "))
    assert step4 == (
        "4. 框架 issue 有 2 筆新回報：#11（新開）、#12（新觀測）。執行 "
        "`python3 .claude/skills/framework-issue/scripts/feedback.py --no-record "
        f"--since {CHECKED_AT}` 看全表，在最後一張必做票結案前分診：讓本版跑不起來的走凍結例外，其他排後續版本"
    )
    assert "#13" not in text
    assert text.index("3. ") < text.index("4. ") < text.index("line_status 不可用時")
    assert feedback_calls(project)[0] == ["--no-record", "--json", "--since", CHECKED_AT]

    context_of(run(tmp_path, "compact"))
    first, second = feedback_calls(project)
    assert since_of(second) > since_of(first)


def test_later_formal_check_wins_over_notice(tmp_path):
    project = tmp_path / "project"
    notice_file(project).parent.mkdir(parents=True)
    notice_file(project).write_text('{"notified_at": "2026-11-01T00:00:00+00:00"}', encoding="utf-8")
    hint_for(tmp_path)
    assert since_of(feedback_calls(project)[0]) == datetime.fromisoformat(CHECKED_AT)


def test_only_own_observations_adds_no_text(tmp_path):
    """署名全部以本專案前綴（tmp 專案目錄名 project）開頭。"""
    text = hint_for(tmp_path, [feedback_row(21, "新觀測", ("project-主控", "project"))])
    assert FEEDBACK_MARK not in text
    assert "4. " not in text
    assert len(feedback_calls(tmp_path / "project")) == 1
    assert notice_file(tmp_path / "project").exists()


@pytest.mark.parametrize("observers", [
    ("projector-1",),
    ("project_b",),
    ("project-主控", "other-主控"),
    (),
])
def test_observation_not_wholly_own_is_listed(tmp_path, observers):
    text = hint_for(tmp_path, [feedback_row(22, "新觀測", observers)])
    assert "框架 issue 有 1 筆新回報：#22（新觀測）" in text


def test_own_prefix_turns_underscore_into_hyphen(mod):
    row = feedback_row(23, "新觀測", ("my-app-主控",))
    assert mod.is_own_observation(row, "my-app")
    assert not mod.is_own_observation(feedback_row(23, "新開", ("my-app-主控",)), "my-app")
    assert mod.own_prefix(Path("/x/my_app")) == "my-app"


@pytest.mark.parametrize("count,tail", [(5, ""), (7, "，另有 2 筆")])
def test_at_most_five_items(tmp_path, count, tail):
    text = hint_for(tmp_path, [feedback_row(n) for n in range(31, 31 + count)])
    listed = "、".join(f"#{n}（新開）" for n in range(31, 36))
    assert f"框架 issue 有 {count} 筆新回報：{listed}{tail}。執行" in text
    assert "#36" not in text


@pytest.mark.parametrize("fake,reason", [
    ({"rc": 3, "stderr": "[framework-issue] 無法執行：gh CLI 未登入\n第二行\n"}, "[framework-issue] 無法執行：gh CLI 未登入"),
    ({"rc": 3}, "結束碼 3"),
    ({"stdout": "not json"}, "輸出無法解析："),
    ({"stdout": "{}"}, "輸出無法解析："),
    ({"stdout": '{"issues": ["x"]}'}, "輸出無法解析："),
])
def test_failed_query_says_unchecked_and_keeps_notice_time(tmp_path, fake, reason):
    text = hint_for(tmp_path, **fake)
    step4 = next(line for line in text.splitlines() if line.startswith("4. "))
    assert step4.startswith(f"4. 框架 issue 的新回報未查（{reason}")
    assert "不代表沒有新回報" in step4
    assert f"--no-record --since {CHECKED_AT}` 補查" in step4
    assert "第二行" not in text
    assert not notice_file(tmp_path / "project").exists()


@pytest.fixture
def feedback_mod(tmp_path, mod, monkeypatch):
    """模組內呼叫 feedback_step：日誌目錄隔離到 tmp 專案。"""
    monkeypatch.setenv("HOOK_TEST_ISOLATION", "1")
    return mod


def test_timeout_says_unchecked(tmp_path, feedback_mod, monkeypatch):
    project = tmp_path / "project"
    write_fake_feedback(project, sleep=5)
    monkeypatch.setattr(feedback_mod, "FEEDBACK_TIMEOUT_SECONDS", 0.5)
    assert "未查（逾時 0.5 秒）" in feedback_mod.feedback_step(project)
    assert not notice_file(project).exists()


def test_unlaunchable_query_says_unchecked(tmp_path, feedback_mod, monkeypatch):
    project = tmp_path / "project"
    write_fake_feedback(project)
    monkeypatch.setattr(feedback_mod.sys, "executable", str(tmp_path / "no-such-python"))
    assert "未查（無法執行：" in feedback_mod.feedback_step(project)
    assert not notice_file(project).exists()


@pytest.mark.parametrize("content", ['{"checked_at": "昨天"}', '{"checked_at": "2026-12-01T00:00:00"}', "{}", "{broken"])
def test_unusable_state_file_does_not_query(tmp_path, feedback_mod, content):
    project = tmp_path / "project"
    write_fake_feedback(project)
    (project / "docs" / "framework-feedback-check.json").write_text(content, encoding="utf-8")
    assert feedback_mod.feedback_step(project) is None
    assert feedback_calls(project) == []


def test_without_state_file_nothing_is_queried(tmp_path):
    text = hint_for(tmp_path, [feedback_row(41)], state=False)
    assert FEEDBACK_MARK not in text
    assert feedback_calls(tmp_path / "project") == []


def test_without_active_version_nothing_is_queried(tmp_path):
    write_session(tmp_path / "home", "999", "主控", SESSION_ID)
    write_config(tmp_path / "project")
    write_fake_feedback(tmp_path / "project", [feedback_row(42)])
    todolist = tmp_path / "project" / "docs" / "todolist.yaml"
    todolist.write_text(todolist.read_text(encoding="utf-8").replace('"active"', '"planned"'), encoding="utf-8")
    text = context_of(run(tmp_path, "clear"))
    assert "發版後回饋檢查" in text
    assert FEEDBACK_MARK not in text
    assert feedback_calls(tmp_path / "project") == []


# ---- 工作線接續提示（source=compact，名稱在現行佇列行上） ----

LANE_NAME = "看板工具"
COORDINATOR = "0.5.0-W1-349"
COORDINATOR_PATH = f"docs/work-logs/v0.5.0/tickets/{COORDINATOR}.md"


def write_lane_project(tmp_path: Path, *lines: str, statuses=("completed", "in_progress")) -> Path:
    """協調票寫入佇列行，另建佇列票 100、101；L6 前一行佇列行被後一行取代。"""
    project = tmp_path / "project"
    write_session(tmp_path / "home", "999", LANE_NAME, SESSION_ID)
    write_config(project)
    queue_lines = lines or (
        f"**L6 現行佇列**（{LANE_NAME}）：099",
        f"**L6 現行佇列**（{LANE_NAME}）：100 → 101",
        "**L7 現行佇列**（別線）：102",
    )
    coordinator = project / COORDINATOR_PATH
    coordinator.write_text(
        coordinator.read_text(encoding="utf-8") + "\n## Solution\n\n" + "\n\n".join(queue_lines) + "\n",
        encoding="utf-8",
    )
    for serial, status in zip(("100", "101"), statuses):
        (coordinator.parent / f"0.5.0-W1-{serial}.md").write_text(
            f"---\nid: 0.5.0-W1-{serial}\nstatus: {status}\n---\n", encoding="utf-8"
        )
    return project


def test_lane_after_compact_gets_reread_hint(tmp_path):
    project = write_lane_project(tmp_path)
    text = context_of(run(tmp_path, "compact"))
    assert text.startswith(f"[工作線接續提示] 本 session 名為「{LANE_NAME}」")
    assert f"1. 現行佇列（協調票 {COORDINATOR}）：L6：100 → 101" in text
    assert step2_of(text) == "2. 重讀進行中的票：`ticket track full 0.5.0-W1-101`"
    assert "ticket track full 0.5.0-W1-100" not in text
    assert "L7" not in text and "主控接續提示" not in text

    command = next(line for line in text.splitlines() if line.startswith("3. ")).split("`")[1]
    assert command == f"grep -nwF -e 'L6' {COORDINATOR_PATH}"
    hits = subprocess.run(shlex.split(command), cwd=project, capture_output=True, text=True, check=True).stdout
    assert "100 → 101" in hits
    assert "L7" not in hits


def test_session_holding_two_lanes_gets_both(tmp_path):
    write_lane_project(
        tmp_path,
        f"**L6 現行佇列**（{LANE_NAME}）：101",
        f"**L13 現行佇列**（{LANE_NAME}）：100",
    )
    text = context_of(run(tmp_path, "compact"))
    assert "L6：101；L13：100" in text
    assert "grep -nwF -e 'L6' -e 'L13' " in text


@pytest.mark.parametrize("statuses,step2", [
    (("completed", "pending"), "2. 佇列中沒有進行中的票，先讀下一張：`ticket track full 0.5.0-W1-101`"),
    (
        ("completed", "closed"),
        "2. 佇列中的票都已結案：依 .claude/pm-rules/parallel-dispatch.md〈分線時線的義務（強制）〉收尾並傳訊主控",
    ),
])
def test_lane_step2_without_in_progress_ticket(tmp_path, statuses, step2):
    write_lane_project(tmp_path, statuses=statuses)
    assert step2_of(context_of(run(tmp_path, "compact"))) == step2


@pytest.mark.parametrize("status,step2", [
    ("in_progress", "2. 重讀進行中的票：`ticket track full 0.4.0-W1-200`"),
    (
        "completed",
        "2. 佇列中的票都已結案：依 .claude/pm-rules/parallel-dispatch.md〈分線時線的義務（強制）〉收尾並傳訊主控",
    ),
])
def test_lane_step2_reads_forwarded_tickets_beside_coordinator(tmp_path, status, step2):
    """換版沿用舊票號的票放在協調票目錄（v0.5.0），不在票號版本（0.4.0）推得的路徑。"""
    project = write_lane_project(tmp_path, f"**L6 現行佇列**（{LANE_NAME}）：0.4.0-W1-200 → 0.4.0-W1-201")
    for serial in ("200", "201"):
        (project / COORDINATOR_PATH).parent.joinpath(f"0.4.0-W1-{serial}.md").write_text(
            f"---\nid: 0.4.0-W1-{serial}\nstatus: {status if serial == '200' else 'completed'}\n---\n",
            encoding="utf-8",
        )
    assert step2_of(context_of(run(tmp_path, "compact"))) == step2


@pytest.mark.parametrize("source,lines", [
    ("clear", ()),
    ("startup", ()),
    ("compact", ("**L6 現行佇列**（別的名稱）：101",)),
    ("compact", (f"**L6 現行佇列**（{LANE_NAME}）：101", f"**L6 現行佇列**（{LANE_NAME}）：（無）")),
])
def test_lane_hint_controls_output_nothing(tmp_path, source, lines):
    """E2 對照：clear、startup、名稱不在佇列行、本線佇列為（無）。"""
    write_lane_project(tmp_path, *lines)
    result = run(tmp_path, source)
    assert result.returncode == 0
    assert result.stdout == ""


def test_lane_with_unresolvable_coordinator_outputs_nothing_and_logs(tmp_path):
    project = write_lane_project(tmp_path)
    (project / "docs" / "todolist.yaml").unlink()
    result = run(tmp_path, "compact")
    assert result.returncode == 0
    assert result.stdout == ""
    log = (project / ".claude" / "hook-logs" / "master-resume-hint" / "hook.log").read_text(encoding="utf-8")
    assert "協調票解析結果 error" in log

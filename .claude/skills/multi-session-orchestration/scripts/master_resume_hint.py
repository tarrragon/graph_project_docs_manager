#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""主控接續提示（SessionStart hook）。

名為「主控」的 session 在 /clear 或 /compact 之後啟動時，以 additionalContext 提示模型：
先呼叫 line-board 的 line_status 判讀各線，再依 line-continuity.md §4 完成自我接續，才處理訊息。
其他名稱、或 source 為 startup／resume 時不輸出任何東西。

例外是工作線：名稱在協調票現行佇列行上的 session 在 compact（含自動壓縮）後收到另一則提示，
列出本線佇列、要重讀的票與取協調票本線段落的 grep 命令；/clear 後由主控重新派發，不提示。

判讀邏輯不在此重寫：各線狀態由 line_status 工具判讀，本 hook 只負責「在對的時機提醒去呼叫它」。

例外是框架 issue 的新回報：有 active 版本且專案做過正式回饋檢查（FEEDBACK_STATE_PATH 存在）時，
本 hook 以 `feedback.py --no-record` 直接查詢，有新項目才列出；查不成時寫「未查」與原因。

session 名稱取自 ~/.claude/sessions/<pid>.json（只讀 *.json，不讀同目錄的 *.key），兩條路徑依序：
1. payload 的 session_id 比對檔內 sessionId，且檔案的行程仍存活（pid 存在、啟動時間與 procStart 相同）。
   resume／compact 沿用同一個 id，已結束行程留下的舊檔可能同 id，所以必須驗存活。
2. 比對不到（/clear 後檔案可能尚未寫入新 id）時，沿父行程鏈找第一個執行檔名含 claude 的祖先，
   只讀那個 pid 的檔，同樣驗存活。停在第一個 claude 祖先，不會走到外層另一個 claude（例如主控以 claude -p 開的子 session）。

失敗一律不阻擋 session 啟動：錯誤寫 stderr 與日誌檔（含 traceback，quality-baseline 規則 4），exit 0。
"""

import json
import os
import re
import subprocess
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import coordination_ticket as ct  # noqa: E402
import queue_line as ql  # noqa: E402

# 主控線的 session 名稱（用戶裁定：名稱為「主控」的 session 就是主控線）
MASTER_NAME = "主控"
# 要提示的 SessionStart 來源：clear 清空對話、compact 只剩摘要；startup／resume 不提示
HINT_SOURCES = ("clear", "compact")
# 工作線只在 compact（含自動壓縮）後提示：/clear 後由主控重新派發
LANE_HINT_SOURCE = "compact"
# 沿父行程鏈找 claude 祖先的最多層數（實際鏈約為 python → uv → sh → claude）
MAX_ANCESTOR_DEPTH = 6
# 祖先行程的執行檔名含此字串即視為 Claude Code 行程
CLAUDE_COMM_MARK = "claude"
# ps -o lstart 須以 UTC、C locale 輸出，才能與 session 檔的 procStart 逐字比對（line-board sessions.ts 同一判準）
PS_ENV = {"TZ": "UTC", "LC_ALL": "C", "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
CONTINUITY_DOC = ".claude/skills/multi-session-orchestration/references/line-continuity.md"
FEEDBACK_SCRIPT = ".claude/skills/framework-issue/scripts/feedback.py"
LOG_HOOK_NAME = "master-resume-hint"
# 正式回饋檢查寫入的狀態檔；只有框架主控方會執行正式檢查，沒有此檔的專案不查框架 issue
FEEDBACK_STATE_PATH = "docs/framework-feedback-check.json"
# 上次查成功的時間（放在日誌目錄，不進版控）
FEEDBACK_NOTICE_FILE = "feedback-notice.json"
# 查詢逾時；hook 在 settings.json 註冊的逾時是 30 秒
FEEDBACK_TIMEOUT_SECONDS = 15
FEEDBACK_MAX_ITEMS = 5
# 列入提示的類別（feedback.py 的類別值）；未標記留言多為主控自己的分診與結案留言，不列
FEEDBACK_CATEGORIES = ("新開", "新觀測")
# todolist 版本條目的 scope 欄；frozen 表示已凍結、進入執行期（縮排規則同 coordination_ticket.py）
SCOPE_LINE = re.compile(r'^    scope:\s*["\']?([^"\'\s#]+)')
# 本檔位於 .claude/skills/multi-session-orchestration/scripts/，parents[3] 即 .claude/（lib package 所在）
CLAUDE_DIR = Path(__file__).resolve().parents[3]


def sessions_dir() -> Path:
    return Path(os.environ.get("HOME", "")) / ".claude" / "sessions"


def read_json_file(path: Path) -> dict | None:
    """讀一個 JSON 檔；讀不到或格式無效時回傳 None（session 檔可能寫到一半、設定檔可能不存在，屬正常情形，不記錯）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def ps_field(pid: int, field: str) -> str | None:
    """以 ps 取行程欄位；行程不存在或 ps 無法執行時回傳 None（呼叫端把 None 當「無此行程」，不需另記錯）。"""
    try:
        out = subprocess.run(["ps", "-o", f"{field}=", "-p", str(pid)], capture_output=True, text=True, timeout=5, env=PS_ENV)
    except (OSError, subprocess.SubprocessError):
        return None
    text = out.stdout.strip()
    return text if out.returncode == 0 and text else None


def parent_pid(pid: int) -> int | None:
    text = ps_field(pid, "ppid")
    return int(text) if text is not None and text.isdigit() else None


def process_comm(pid: int) -> str:
    return ps_field(pid, "comm") or ""


def is_alive_session(data: dict) -> bool:
    """session 檔的行程是否仍是同一個：pid 存在且啟動時間與 procStart 相同；檔內沒有 procStart 時只看 pid 存在。"""
    pid = data.get("pid")
    if not isinstance(pid, int):
        return False
    lstart = ps_field(pid, "lstart")
    if lstart is None:
        return False
    recorded = data.get("procStart")
    if not isinstance(recorded, str):
        return True
    return " ".join(lstart.split()) == " ".join(recorded.split())


def name_of(data: dict) -> str | None:
    name = data.get("name")
    return name if isinstance(name, str) else None


def name_by_session_id(session_id: str) -> str | None:
    """路徑 1：sessionId 相同且行程存活的 session 檔；多份都符合時記 warning 並取第一份（依檔名排序）。"""
    if not session_id:
        return None
    matches = [
        data
        for path in sorted(sessions_dir().glob("*.json"))
        if (data := read_json_file(path)) is not None and data.get("sessionId") == session_id and is_alive_session(data)
    ]
    if len(matches) > 1:
        log_line(f"WARNING sessionId {session_id[:8]} 對應 {len(matches)} 份存活的 session 檔，取第一份")
    return name_of(matches[0]) if matches else None


def nearest_claude_ancestor(start_pid: int) -> int | None:
    """路徑 2 的起點：沿父行程鏈找第一個執行檔名含 claude 的祖先；找不到時回傳 None。"""
    pid: int | None = start_pid
    for _ in range(MAX_ANCESTOR_DEPTH):
        if pid is None or pid <= 1:
            return None
        if CLAUDE_COMM_MARK in os.path.basename(process_comm(pid)).lower():
            return pid
        pid = parent_pid(pid)
    return None


def name_by_ancestor() -> str | None:
    """路徑 2：最近的 claude 祖先的 <pid>.json，且行程存活。"""
    pid = nearest_claude_ancestor(os.getppid())
    if pid is None:
        return None
    data = read_json_file(sessions_dir() / f"{pid}.json")
    return name_of(data) if data is not None and is_alive_session(data) else None


def session_name(session_id: str) -> str | None:
    """本 session 的名稱：路徑 1 優先（比對到就不看路徑 2），比對不到才走路徑 2；都找不到時回傳 None。"""
    by_id = name_by_session_id(session_id)
    return by_id if by_id is not None else name_by_ancestor()


def has_active_version(project_dir: Path) -> bool:
    """todolist 是否有 status=active 的版本；讀不到 todolist 視為沒有（none 分支只用來分辨成因）。"""
    try:
        text = (project_dir / ct.TODOLIST_RELATIVE_PATH).read_text(encoding="utf-8")
    except OSError:
        # 讀不到時 resolver 已回 error，不會走到 none 分支；此處只做保守預設
        return False
    return bool(ct.version_worklogs(text, "active"))


def is_active_scope_frozen(project_dir: Path) -> bool:
    """active 版本中是否有任一個已凍結（scope: frozen）；讀不到 todolist 視為沒有。"""
    try:
        text = (project_dir / ct.TODOLIST_RELATIVE_PATH).read_text(encoding="utf-8")
    except OSError:
        # 讀不到時 resolver 已回 error，不會用到這個值；此處只做保守預設
        return False
    active = {version for version, _worklog in ct.version_worklogs(text, "active")}
    current = None
    for line in text.split("\n"):
        version = ct.VERSION_LINE.match(line)
        if version:
            current = version.group(1)
            continue
        scope = SCOPE_LINE.match(line)
        if scope and current in active and scope.group(1) == "frozen":
            return True
    return False


def coordination_ticket(project_dir: Path) -> dict:
    """協調票解析結果，另附 has_active_version（版本空窗時提示要先做發版後回饋檢查）；
    kind 為 none 時再附 is_frozen，供提示選開線或單一線。"""
    resolved = ct.resolve_coordination_ticket(project_dir)
    resolved["has_active_version"] = has_active_version(project_dir)
    if resolved["kind"] == "none":
        resolved["is_frozen"] = is_active_scope_frozen(project_dir)
    return resolved


def feedback_reminder(has_active: bool) -> str:
    """版本空窗（沒有 active 版本）時的發版後回饋檢查提醒；有 active 版本時為空字串。"""
    if has_active:
        return ""
    return (
        f"版本空窗時先做發版後回饋檢查：執行 `python3 {FEEDBACK_SCRIPT}` 列出上一版發版後的回饋，"
        "依 .claude/pm-rules/version-progression.md〈版本生命週期〉「發版後回饋檢查」分診，"
        "有承諾未達成的回報就先發 patch，沒有才以 `version-release start --version <下一版>` 轉 active。"
    )


def none_step(has_active: bool, is_frozen: bool = False) -> str:
    """協調票為 none 時的第 2 步：已凍結列多線開線計畫表，未凍結預設單一線且不發問。"""
    cause = (
        "active 與 planned 版本裡都沒有標記 coordination: true 的進行中票"
        if has_active
        else "todolist 沒有 active 版本（上一版已完成、下一版尚未轉 active），"
        "planned 版本裡也沒有標記 coordination: true 的進行中票"
    )
    if is_frozen:
        action = (
            "本版已凍結：以 ticket create --coordination 建協調票，"
            f"列多線開線計畫表請用戶確認（{CONTINUITY_DOC} §5）"
        )
    else:
        action = (
            "規劃期預設單一線，不詢問用戶：把〈主控接續〉段寫進當前處理的票，下次接續先讀該票；"
            f"凍結後再列多線開線計畫表（{CONTINUITY_DOC} §3）"
        )
    return f"2. 找不到協調票，成因：{cause}。{feedback_reminder(has_active)}{action}"


def ticket_step(resolved: dict) -> str:
    """提示第 2 步：依 ok／none／multiple（及 error）給不同文字。"""
    kind = resolved["kind"]
    if kind == "ok":
        ticket = resolved["ticket"]
        note = "（登記在 planned 版本）" if resolved.get("version_status") == "planned" else ""
        step = f"2. 讀協調票 {ticket}{note} 的 ## Solution 最後幾段（ticket track full {ticket}），找出前一個主控最後處理的事項與待辦"
        reminder = feedback_reminder(resolved.get("has_active_version", True))
        return f"{step}。{reminder}" if reminder else step
    if kind == "multiple":
        listed = "、".join(c["ticket"] for c in resolved["candidates"])
        return f"2. 找到多張協調票（{listed}），無法自動判定：列出候選請用戶裁定哪一張，再繼續"
    if kind == "none":
        return none_step(resolved.get("has_active_version", True), resolved.get("is_frozen", False))
    return f"2. 協調票解析失敗（{resolved['reason']}）：先請用戶確認協調票，再繼續"


def record_step(source: str, resolved: dict) -> str:
    """提示第 3 步：寫〈主控接續〉段的位置。

    none 時沒有協調票可寫：已凍結寫進新建的協調票，未凍結寫進當前處理的票；其餘情況沿用協調票。
    """
    section = f"〈主控接續（{source}，@now@）〉段"
    tail = "推送，並先向用戶回報各線狀態與下一步"
    if resolved["kind"] == "none":
        place = "新建的協調票" if resolved.get("is_frozen") else "當前處理的票"
        return f"3. 依 {CONTINUITY_DOC} §4 在{place}寫{section}、{tail}"
    return f"3. 依 {CONTINUITY_DOC} §4 在協調票追加{section}、{tail}"


def time_in_file(path: Path, key: str) -> datetime | None:
    """JSON 檔內的 ISO 8601 時間；檔案不存在、欄位缺、沒有時區時回傳 None。

    檔案存在但讀不出內容、或值不是 ISO 格式時另記日誌。
    """
    data = read_json_file(path)
    if data is None:
        if path.exists():
            log_line(f"WARNING {path} 不是可讀的 JSON 物件")
        return None
    value = data.get(key)
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        log_line(f"WARNING {path} 的 {key} 不是 ISO 8601 時間：{exc}")
        return None
    return parsed if parsed.tzinfo is not None else None


def feedback_since(project_dir: Path) -> datetime | None:
    """查詢界線：上次正式回饋檢查與上次提示的較晚者；沒做過正式檢查時回傳 None（不查）。"""
    checked_at = time_in_file(project_dir / FEEDBACK_STATE_PATH, "checked_at")
    if checked_at is None:
        return None
    notified_at = time_in_file(log_dir_path() / FEEDBACK_NOTICE_FILE, "notified_at")
    return checked_at if notified_at is None else max(checked_at, notified_at)


def query_feedback(project_dir: Path, since: datetime) -> tuple[list | None, str]:
    """執行 feedback.py（不寫正式檢查的狀態檔）；成功回 (issues, "")，失敗回 (None, 原因)。"""
    command = [
        sys.executable, str(project_dir / FEEDBACK_SCRIPT),
        "--no-record", "--json", "--since", since.isoformat(),
    ]
    try:
        result = subprocess.run(
            command, cwd=project_dir, capture_output=True, encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=FEEDBACK_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return None, f"逾時 {FEEDBACK_TIMEOUT_SECONDS} 秒"
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return None, f"無法執行：{exc}"
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        return None, lines[0] if lines else f"結束碼 {result.returncode}"
    try:
        issues = json.loads(result.stdout)["issues"]
        for row in issues:
            row["number"], row["category"]  # 缺欄位或不是物件時當作無法解析
    except (ValueError, KeyError, TypeError) as exc:
        return None, f"輸出無法解析：{exc!r}"
    return issues, ""


def own_prefix(project_dir: Path) -> str:
    """本專案的觀測署名前綴（與 section_comment._project_owner_prefix 同規則：主 repo 目錄名，底線改連字號）。"""
    return project_dir.name.replace("_", "-")


def is_own_observation(row: dict, prefix: str) -> bool:
    """新觀測的署名全部屬於本專案；前綴後緊接英數或底線（如 project 對 projector-1）不算。"""
    observers = row.get("observers")
    if row["category"] != "新觀測" or not observers:
        return False
    own = re.compile(re.escape(prefix) + r"(?![A-Za-z0-9_])")
    return all(own.match(str(observer)) for observer in observers)


def record_notified(at: datetime) -> None:
    """記下本次查詢的開始時間，作為下次的界線；寫不進去只記日誌（下次會重列同一批）。"""
    try:
        log_dir = log_dir_path()
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / FEEDBACK_NOTICE_FILE).write_text(json.dumps({"notified_at": at.isoformat()}), encoding="utf-8")
    except OSError as exc:
        log_line(f"WARNING 寫不進 {FEEDBACK_NOTICE_FILE}：{exc}")


def feedback_step(project_dir: Path) -> str | None:
    """提示第 4 步：框架 issue 的新回報。不查詢或沒有新項目時回傳 None。"""
    since = feedback_since(project_dir)
    if since is None:
        return None
    command = f"python3 {FEEDBACK_SCRIPT} --no-record --since {since.isoformat()}"
    started = datetime.now(timezone.utc)
    issues, reason = query_feedback(project_dir, since)
    if issues is None:
        log_line(f"WARNING 框架 issue 的新回報未查：{reason}")
        return f"4. 框架 issue 的新回報未查（{reason}），不代表沒有新回報；接續完成後執行 `{command}` 補查"
    record_notified(started)
    prefix = own_prefix(project_dir)
    rows = [r for r in issues if r["category"] in FEEDBACK_CATEGORIES and not is_own_observation(r, prefix)]
    if not rows:
        return None
    listed = "、".join(f"#{r['number']}（{r['category']}）" for r in rows[:FEEDBACK_MAX_ITEMS])
    rest = len(rows) - FEEDBACK_MAX_ITEMS
    more = f"，另有 {rest} 筆" if rest > 0 else ""
    return (
        f"4. 框架 issue 有 {len(rows)} 筆新回報：{listed}{more}。執行 `{command}` 看全表，"
        "在最後一張必做票結案前分診：讓本版跑不起來的走凍結例外，其他排後續版本"
    )


def hint_text(source: str, resolved: dict, feedback: str | None = None) -> str:
    """提示模型的文字：要求先呼叫 line_status 完成自我接續，再處理訊息。"""
    return "\n".join(
        [
            f"[主控接續提示] 本 session 名為「{MASTER_NAME}」，剛經過 /{source}。處理任何訊息之前，先完成自我接續：",
            "1. 以 ToolSearch 搜尋 line_status，呼叫 mcp__line-board__line_status，取得各線接續狀態與過期項",
            ticket_step(resolved),
            record_step(source, resolved),
            *([feedback] if feedback else []),
            "line_status 不可用時，改依同檔 §3 的備援步驟判讀。",
        ]
    )


def lanes_of(name: str, project_dir: Path) -> dict | None:
    """名稱在現行佇列行上的線：{"ticket", "path", "lanes": [{lane, queue, tickets}]}。

    名稱不在任何現行佇列行上、或協調票解析不到／讀不到（另記日誌）時回傳 None。
    """
    resolved = ct.resolve_coordination_ticket(project_dir)
    if resolved["kind"] != "ok":
        log_line(f"WARNING 協調票解析結果 {resolved['kind']}，「{name}」不輸出工作線提示：{resolved['reason'] or ''}")
        return None
    path = Path(resolved["path"])
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        log_line(f"WARNING 協調票讀不到，「{name}」不輸出工作線提示：{exc}")
        return None
    queues = {line["lane"]: line["queue"] for line in ql.parse_lane_lines(text)}
    prefix = ql.ticket_prefix_of(resolved["ticket"]) or ""
    lanes = [
        {"lane": lane["lane"], "queue": queues[lane["lane"]], "tickets": [t["id"] for t in lane["tickets"]]}
        for lane in ql.parse_lanes(text, prefix)
        if ql.is_current_lane(lane) and lane["session"] == name
    ]
    return {"ticket": resolved["ticket"], "path": path, "lanes": lanes} if lanes else None


def ticket_status(ticket_id: str, tickets_dir: Path, project_dir: Path) -> str | None:
    """票檔 frontmatter 的 status；票檔讀不到時回傳 None。

    先找協調票所在目錄：換版的票沿用舊票號，依票號版本推得的路徑找不到。
    """
    path = tickets_dir / f"{ticket_id}.md"
    if not path.exists():
        path = ct.resolve_ticket_file(ticket_id, project_dir)
    return ct.read_frontmatter_fields(path).get("status") if path is not None else None


def reread_step(ticket_ids: list, tickets_dir: Path, project_dir: Path) -> str:
    """工作線提示第 2 步：重讀進行中的票；沒有進行中的票時讀下一張，全部結案時收尾。"""
    status = {ticket_id: ticket_status(ticket_id, tickets_dir, project_dir) for ticket_id in ticket_ids}
    active = [t for t, s in status.items() if s == "in_progress"]
    remaining = [t for t, s in status.items() if s not in ct.CLOSED_STATUSES]
    if active:
        return "2. 重讀進行中的票：" + "、".join(f"`ticket track full {t}`" for t in active)
    if remaining:
        return f"2. 佇列中沒有進行中的票，先讀下一張：`ticket track full {remaining[0]}`"
    return "2. 佇列中的票都已結案：依 .claude/pm-rules/parallel-dispatch.md〈分線時線的義務（強制）〉收尾並傳訊主控"


def lane_hint_text(name: str, held: dict, project_dir: Path) -> str:
    """工作線的提示文字：線號、佇列、重讀命令。協調票只取本線的行，不要求讀全文。"""
    lanes = held["lanes"]
    path = held["path"]
    shown = path.relative_to(project_dir) if path.is_relative_to(project_dir) else path
    queues = "；".join(f"L{lane['lane']}：{lane['queue']}" for lane in lanes)
    patterns = " ".join(f"-e 'L{lane['lane']}'" for lane in lanes)
    ticket_ids = list(dict.fromkeys(t for lane in lanes for t in lane["tickets"]))
    return "\n".join(
        [
            f"[工作線接續提示] 本 session 名為「{name}」，剛經過壓縮，對話只剩摘要。繼續之前先重讀票面：",
            f"1. 現行佇列（協調票 {held['ticket']}）：{queues}",
            reread_step(ticket_ids, path.parent, project_dir),
            f"3. 協調票寫給本線的段落：`grep -nwF {patterns} {shown}`，只讀命中的段落，不必讀全文",
            "4. 以票面與 git 核對摘要裡的狀態，確認在途的代理人與背景命令是否還在執行，再繼續佇列",
        ]
    )


def session_start_output(text: str) -> dict:
    """SessionStart hook 的 additionalContext 輸出結構，主控與工作線共用。"""
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}


def build_output(payload: dict, project_dir: Path) -> dict | None:
    """依 payload 決定是否輸出提示；不提示時回傳 None。"""
    source = payload.get("source")
    if source not in HINT_SOURCES:
        return None
    name = session_name(str(payload.get("session_id") or ""))
    if name != MASTER_NAME:
        held = lanes_of(name, project_dir) if name and source == LANE_HINT_SOURCE else None
        return session_start_output(lane_hint_text(name, held, project_dir)) if held else None
    resolved = coordination_ticket(project_dir)
    # 版本空窗的提示已要求做正式回饋檢查，不重複查
    feedback = feedback_step(project_dir) if resolved["has_active_version"] else None
    return session_start_output(hint_text(source, resolved, feedback))


def project_dir() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def state_dir() -> Path:
    """共用狀態根（todolist、協調設定、票面）：linked worktree 內解析到主 checkout。

    `.claude/lib` 不可達時退回 project_dir()。
    """
    sys.path.insert(0, str(CLAUDE_DIR))
    try:
        from lib.hook_base import get_shared_state_root
    except ImportError:
        return project_dir()
    return get_shared_state_root(project_dir())


def log_dir_path() -> Path:
    """日誌目錄：優先經 hook_logging.get_hook_log_dir（linked worktree 內解析到主 repo）。

    `.claude/lib` 不可達時退回 project_dir() 下的相對位置。
    """
    sys.path.insert(0, str(CLAUDE_DIR))
    try:
        from lib.hook_logging import get_hook_log_dir
    except ImportError:
        return project_dir() / ".claude" / "hook-logs" / LOG_HOOK_NAME
    return get_hook_log_dir(LOG_HOOK_NAME)


def log_line(message: str) -> None:
    """寫日誌檔；寫不進去時只能放棄（錯誤路徑已另寫 stderr）。"""
    try:
        log_dir = log_dir_path()
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / "hook.log").open("a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat(timespec='seconds')}] {message}\n")
    except OSError:
        pass


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        output = build_output(payload if isinstance(payload, dict) else {}, state_dir())
        if output is not None:
            print(json.dumps(output, ensure_ascii=False))
    except Exception as exc:  # 任何失敗都不阻擋 session 啟動；雙通道記錄
        sys.stderr.write(f"[master-resume-hint] error: {exc!r}\n")
        log_line(f"ERROR {traceback.format_exc()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

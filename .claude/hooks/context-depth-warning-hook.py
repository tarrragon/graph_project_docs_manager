#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""context-depth-warning-hook (Stop event)

Why:
  用戶需求：context 合計超過 400K 時，提示做 compact 或換 session。
  背景：早期分析發現 cache_read 達 ~230K 後 tool-call malformed 復發率升高，
  深 context 的 retry 成本也是提早收斂的理由之一。

Consequence（不處理的代價）:
  用戶在無提示下持續累積 context，品質與回合成本惡化而難以察覺根因。

Action:
  每個 Stop event 讀 transcript 最後一則 assistant entry 的 usage，合計
  input_tokens + cache_creation_input_tokens + cache_read_input_tokens，
  達門檻即以 emit_hook_output 輸出 additionalContext（模型可見）。判定順序：
  逐字稿用量 -> 門檻與去重 -> 主控 session（不送）-> 自動壓縮開啟（不送）-> 輸出。

  門檻：環境變數 CONTEXT_DEPTH_WARNING_THRESHOLD > payload 的
  context_window.context_window_size 的 40% > 400K。

  去重：每個 compact 週期一次。state file 記 {session_id: true}；鍵存在即視為
  已提示。合計降回門檻以下時刪除該鍵，再超過會重新提示。主控與自動壓縮兩種
  略過也寫入狀態，同一週期不再重複查。

  處置依是否持票：持有進行中的票只請用戶 /compact；未持票才請用戶關閉本
  session 另開。pm-registry 讀不到時視為持有。

量測口徑與門檻差異:
  本 hook 取逐字稿最後一則回應的 token 合計；Session Context Guard 與
  line_status 取 line-board 用量檔的百分比，門檻為一般線 45%／30%、主控 60%。
  兩者數字不可直接比較。

  環境變數覆寫：CONTEXT_DEPTH_WARNING_THRESHOLD、CONTEXT_DEPTH_WARNING_STATE
  （state 檔路徑，供測試隔離）。

  永遠 exit 0：本 hook 為提示性質，禁 exit 2 阻擋 Stop（與同 Stop event 的
  malformed-tool-call-detector 職責分離——後者 exit 2 阻擋格式錯誤，本 hook
  僅提示深度，不打斷對話）。所有 IO/解析失敗吞掉並 exit 0，但寫檔案日誌
  （雙通道可觀測性，quality-baseline 規則 4）。
"""

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib import emit_hook_output, get_hook_log_dir  # noqa: E402

# 主控辨識沿用 master_resume_hint（匯入延後到 is_master_session，失敗不拖垮整支 hook）
MASTER_SCRIPTS_DIR = (
    Path(__file__).resolve().parent.parent / "skills" / "multi-session-orchestration" / "scripts"
)

# 狀態與日誌目錄經 get_hook_log_dir 取得：linked worktree 內解析到主 checkout
# 的 .claude/hook-logs/<hook 名>，多個 checkout 共用同一份 state（以 session_id 分鍵）
LOG_DIR = get_hook_log_dir("context-depth-warning")
LOG_FILE = LOG_DIR / "context-depth-warning.log"
DEFAULT_STATE_FILE = LOG_DIR / "context-depth-warning-state.json"

# 常數（集中管理，模組頂層）
DEFAULT_THRESHOLD = 400_000  # 取不到 context window 時的門檻
THRESHOLD_PERCENT = 40  # 用戶定的 400K 是在 1,000,000 的 window 上
PS_TIMEOUT_SECONDS = 2
SETTINGS_FLAG = " --settings"
AUTO_COMPACT_KEY = "autoCompactEnabled"
USAGE_FIELDS = (
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)


def _state_file() -> Path:
    """state file 路徑（可由環境變數覆寫，供測試隔離）。"""
    override = os.environ.get("CONTEXT_DEPTH_WARNING_STATE")
    return Path(override) if override else DEFAULT_STATE_FILE


def log(message: str) -> None:
    """雙通道可觀測性：寫檔案日誌（stderr 留給提示訊息本身）。"""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except Exception as exc:  # noqa: BLE001 - 日誌失敗不可反過來阻斷主流程
        sys.stderr.write(f"[context-depth-warning] log 失敗: {exc}\n")


def read_last_total_context(transcript_path: str) -> Optional[int]:
    """從 transcript JSONL 取最後一則 assistant entry 的
    usage 合計（input + cache_creation + cache_read）。讀不到回 None。"""
    path = Path(transcript_path)
    if not path.is_file():
        return None

    last_value: Optional[int] = None
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                message = entry.get("message") or entry
                if message.get("role") != "assistant":
                    continue
                usage = message.get("usage")
                if not isinstance(usage, dict):
                    continue
                if not isinstance(usage.get("cache_read_input_tokens"), int):
                    continue
                last_value = sum(
                    v for v in (usage.get(f) for f in USAGE_FIELDS)
                    if isinstance(v, int)
                )
    except Exception as exc:  # noqa: BLE001
        log(f"讀 transcript 失敗: {exc}")
        return None
    return last_value


def context_window_size(payload: dict) -> Optional[int]:
    """payload 的 context_window.context_window_size；沒有或非正整數回 None。"""
    window = payload.get("context_window")
    if not isinstance(window, dict):
        return None
    size = window.get("context_window_size")
    if isinstance(size, int) and not isinstance(size, bool) and size > 0:
        return size
    return None


def resolve_threshold(payload: dict) -> int:
    """門檻：環境變數 > context window 的 THRESHOLD_PERCENT% > DEFAULT_THRESHOLD。"""
    override = os.environ.get("CONTEXT_DEPTH_WARNING_THRESHOLD")
    if override is not None:
        try:
            return int(override)
        except ValueError:
            log(f"CONTEXT_DEPTH_WARNING_THRESHOLD 非整數，忽略: {override!r}")
    window_size = context_window_size(payload)
    if window_size is not None:
        return window_size * THRESHOLD_PERCENT // 100
    return DEFAULT_THRESHOLD


def should_warn(total_context: int, threshold: int, already_warned: bool) -> bool:
    """是否應提示：達門檻且本 compact 週期尚未提示。"""
    return total_context >= threshold and not already_warned


def is_master_session(session_id: str) -> bool:
    """session 名稱是否為主控；匯入或解析失敗視為非主控（照常提示）。"""
    try:
        if str(MASTER_SCRIPTS_DIR) not in sys.path:
            sys.path.insert(0, str(MASTER_SCRIPTS_DIR))
        from master_resume_hint import MASTER_NAME, session_name

        return session_name(session_id) == MASTER_NAME
    except Exception as exc:  # noqa: BLE001 - 名稱解析失敗不得讓提示失效
        message = f"session 名稱解析失敗，視為非主控: {type(exc).__name__}: {exc}"
        sys.stderr.write(f"[context-depth-warning] {message}\n")
        log(message)
        return False


def _bool_setting(data: object) -> Optional[bool]:
    value = data.get(AUTO_COMPACT_KEY) if isinstance(data, dict) else None
    return value if isinstance(value, bool) else None


def _setting_from_file(path: Path) -> Optional[bool]:
    """設定檔的 autoCompactEnabled；檔案不存在屬正常，讀取或解析失敗記日誌。"""
    try:
        return _bool_setting(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log(f"讀設定檔失敗 {path}: {type(exc).__name__}: {exc}")
        return None


def _setting_from_command_line() -> Optional[bool]:
    """以 CLAUDE_PID 查父行程命令列的 --settings（內嵌 JSON 或設定檔路徑）。"""
    pid = os.environ.get("CLAUDE_PID", "")
    if not pid.isdigit():
        return None
    try:
        proc = subprocess.run(
            ["ps", "-ww", "-o", "args=", "-p", pid],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=PS_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"ps 執行失敗: {type(exc).__name__}: {exc}")
        return None
    if proc.returncode != 0:
        log(f"ps 結束碼 {proc.returncode} pid={pid}")
        return None

    _, found, rest = proc.stdout.strip().partition(SETTINGS_FLAG)
    if not found or rest[:1] not in (" ", "="):
        return None
    value = rest[1:].lstrip()
    if value.startswith("{"):
        try:
            return _bool_setting(json.JSONDecoder().raw_decode(value)[0])
        except ValueError as exc:
            log(f"--settings 內嵌 JSON 解析失敗: {exc}")
            return None
    parts = value.split()
    return _setting_from_file(Path(parts[0])) if parts else None


def auto_compact_enabled() -> Optional[bool]:
    """自動壓縮是否開啟：命令列 > 專案設定檔 > 使用者設定檔；都沒有回 None。"""
    value = _setting_from_command_line()
    if value is not None:
        return value
    candidates = []
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR")
    if project_dir:
        claude_dir = Path(project_dir) / ".claude"
        candidates += [claude_dir / "settings.local.json", claude_dir / "settings.json"]
    try:
        # 不讀環境變數 HOME：Windows 通常沒有它
        home = Path.home()
        candidates += [home / ".claude" / "settings.json", home / ".claude.json"]
    except RuntimeError as exc:
        log(f"取不到家目錄，略過使用者層設定檔: {exc}")
    for path in candidates:
        value = _setting_from_file(path)
        if value is not None:
            return value
    return None


def holds_ticket(session_id: str) -> bool:
    """本 session 是否持有進行中的票；讀不到一律視為持有（只請 /compact，不請關閉）。"""
    try:
        from lib.pm_registry import DEGRADED_READ_KEY, get_registry_paths, read_registry

        paths = get_registry_paths()
        if paths is None:
            log("pm-registry 路徑解析不到，視為持有票")
            return True
        registry = read_registry(paths[0])
        entry = registry["sessions"].get(session_id)
        if registry.get(DEGRADED_READ_KEY) or not isinstance(entry, dict):
            log(f"pm-registry 讀不到本 session，視為持有票 session={session_id!r}")
            return True
        tickets = entry.get("tickets")
        return bool(tickets) if isinstance(tickets, list) else True
    except Exception as exc:  # noqa: BLE001
        log(f"讀 pm-registry 失敗，視為持有票: {type(exc).__name__}: {exc}")
        return True


def load_state(state_file: Path) -> dict:
    """讀去重 state（{session_id: true}）。失敗回空 dict。"""
    try:
        if not state_file.is_file():
            return {}
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        log(f"讀 state 失敗: {exc}")
        return {}


def save_state(state_file: Path, state: dict) -> None:
    """寫去重 state。失敗僅記錄，不阻斷主流程。"""
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001
        log(f"寫 state 失敗: {exc}")


def _warning_text(
    total_context: int, threshold: int, window_size: Optional[int], has_ticket: bool
) -> str:
    share = (
        f"，占 context window {total_context * 100 // window_size}%" if window_size else ""
    )
    head = (
        f"[context-depth-warning] 當前 context 合計約 {total_context // 1000}K tokens"
        f"（input + cache_creation + cache_read{share}），"
        f"已超過提示門檻 {threshold // 1000}K。"
    )
    if has_ticket:
        action = (
            "本 session 持有進行中的票：做到可交接點後，"
            "請用戶執行 /compact（模型無法自行觸發），不換 session。"
        )
    else:
        action = (
            "本 session 沒有進行中的票：先把進度寫進 ticket，有主控時回報主控收線，"
            "再請用戶關閉本 session 並另開新 session。"
        )
    return head + action


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    transcript_path = payload.get("transcript_path", "")
    session_id = payload.get("session_id", "")
    if not transcript_path:
        return 0

    total_context = read_last_total_context(transcript_path)
    if total_context is None:
        return 0

    threshold = resolve_threshold(payload)
    state_file = _state_file()
    state = load_state(state_file)

    if total_context < threshold:
        if session_id in state:  # 降回門檻以下：清除去重，再超過會重新提示
            del state[session_id]
            save_state(state_file, state)
        return 0

    if not should_warn(total_context, threshold, session_id in state):
        return 0

    state[session_id] = True
    save_state(state_file, state)
    detail = f"session={session_id!r} total={total_context} threshold={threshold}"
    if is_master_session(session_id):
        log(f"主控 session，不提示 {detail}")
        return 0
    if auto_compact_enabled() is True:
        log(f"自動壓縮已開啟，不提示 {detail}")
        return 0

    has_ticket = holds_ticket(session_id)
    log(f"提示 context 深度 {detail} has_ticket={has_ticket}")
    text = _warning_text(total_context, threshold, context_window_size(payload), has_ticket)
    emit_hook_output("Stop", additional_context=text)
    return 0


# ---------------------------------------------------------------------------
# 內嵌 self-test（仿 malformed-detector 設計，由 --self-test 分支執行）
# ---------------------------------------------------------------------------


def _self_test() -> list:
    """執行純函式層級的閾值 / 去重 self-test，回傳失敗描述清單（空=全通過）。"""
    failures = []
    threshold = DEFAULT_THRESHOLD

    if should_warn(threshold - 1, threshold, already_warned=False):
        failures.append("低於門檻不應觸發，卻觸發")
    if not should_warn(threshold, threshold, already_warned=False):
        failures.append("到門檻首次應觸發，卻未觸發")
    if should_warn(threshold, threshold, already_warned=True):
        failures.append("已提示不應重複，卻重複")

    return failures


if __name__ == "__main__":
    if "--self-test" in sys.argv[1:]:
        problems = _self_test()
        if problems:
            sys.stderr.write("[context-depth-warning] self-test 失敗:\n")
            for item in problems:
                sys.stderr.write(f"  - {item}\n")
            sys.exit(1)
        sys.stdout.write(
            "[context-depth-warning] self-test 通過：閾值/去重 3 案例\n"
        )
        sys.exit(0)
    sys.exit(main())

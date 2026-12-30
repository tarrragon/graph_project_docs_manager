#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""
Hook Liveness 彙整

SessionStart 觸發，讀取上一個完成 session 的 liveness 索引
（.claude/hook-logs/_liveness/<session_id>.jsonl），比對 settings.json
註冊表，將「已載入 / 本 session 從未觸發 / 未涵蓋（無 liveness 探針）」
三類清單寫入自身日誌，供事後查證「hook 是否已載入」時直接查詢，不需
依賴對照組（另一持續寫入的 hook）或即時探針推論。

三類清單定義：
- 已載入：涵蓋範圍內（run_hook_safely 覆蓋）且該 session 有 liveness 紀錄
- 本 session 從未觸發：涵蓋範圍內但該 session 無 liveness 紀錄（可能是該
  session 未觸發對應事件，非必然異常）
- 未涵蓋（無 liveness 探針）：hook 檔案未呼叫 run_hook_safely（如 lib
  import 失敗時定義自訂 no-op stub 的降級路徑），本機制無法觀測

不比對「本 session」（觸發本 hook 的新 session）而比對「上一個完成 session」
的理由：SessionStart 是新 session 的第一個事件，此時新 session 自己的
liveness 檔案尚無實質資料（僅本 hook自身剛寫入的一筆），比對上一個完成
session 才能反映有意義的覆蓋率。

送模型的只有裸路徑註冊警告。啟動時不執行其他 hook：hook 崩潰或逾時由
hook-nonblocking-error-relay-hook 在該 hook 觸發後轉告。已註冊而還沒被觸發過的
hook 壞掉時，要到它第一次觸發才看得到；升級後的全量 import 檢查由
.claude/scripts/test-hook-imports.sh 執行。單支查詢用 ticket track hook-liveness。
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib.hook_base import get_code_root
from lib.hook_logging import (
    setup_hook_logging,
    run_hook_safely,
    get_project_root,
    get_shared_state_root,
    ENV_SESSION_ID,
    LIVENESS_SUBDIR,
)
from lib.hook_io import read_json_from_stdin, emit_hook_output
from lib.hook_registry import merge_dispatch_registry

HOOK_NAME = "hook-liveness-summary"

TEST_SESSION_ID_PREFIX = "pytest-"  # 測試 session 專屬 id 前綴，選取最近索引檔時略過


def _iter_registered_hook_commands(settings: dict):
    """走訪 settings.json 的 hooks 區塊，逐一 yield `.claude/hooks/*.py` 的
    command 字串。"""
    hooks_cfg = settings.get("hooks", {})
    for event_entries in hooks_cfg.values():
        if not isinstance(event_entries, list):
            continue
        for group in event_entries:
            if not isinstance(group, dict):
                continue
            for entry in group.get("hooks", []):
                if not isinstance(entry, dict):
                    continue
                command = entry.get("command", "")
                if "/.claude/hooks/" not in command or not command.endswith(".py"):
                    # 僅涵蓋 .claude/hooks/ 直屬檔案；skills/scripts 下的
                    # hook 有各自的 hook_name 慣例，不在本次彙整範圍
                    continue
                yield command


def _registered_hook_names(settings: dict) -> set:
    """從 settings.json 擷取所有 .claude/hooks/*.py 的檔名（去副檔名）"""
    return {Path(command).stem for command in _iter_registered_hook_commands(settings)}


def _covered_by_run_hook_safely(root: Path, hook_names: set) -> set:
    """回傳有呼叫 run_hook_safely 的 hook 名稱子集（有 liveness 探針）"""
    covered = set()
    hooks_dir = root / ".claude" / "hooks"
    for name in hook_names:
        candidate = hooks_dir / "{}.py".format(name)
        if not candidate.exists():
            continue
        try:
            text = candidate.read_text(encoding="utf-8")
        except OSError:
            continue
        if "run_hook_safely" in text:
            covered.add(name)
    return covered


def _liveness_dir(root: Path) -> Path:
    """liveness 索引目錄：與 hook_logging 寫入端同根（共用狀態根）。"""
    return get_shared_state_root(root) / ".claude" / "hook-logs" / LIVENESS_SUBDIR


def _most_recent_completed_liveness_file(root: Path, exclude_session_id: str):
    """取得最近修改的 liveness 檔案，排除當前 session 自己的檔案與測試 session 檔。

    pytest- 前綴為測試 session 專屬 id（見 liveness_session_isolation.py）；
    該類檔案不代表真實 session 的 hook 載入狀態，即使 mtime 最新也不可選。
    """
    liveness_dir = _liveness_dir(root)
    if not liveness_dir.is_dir():
        return None
    candidates = [
        p for p in liveness_dir.glob("*.jsonl")
        if p.stem != exclude_session_id
        and not p.stem.startswith(TEST_SESSION_ID_PREFIX)
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _invoked_hook_names(liveness_file: Path) -> set:
    """解析 liveness 索引檔，回傳出現過的 hook 名稱集合"""
    invoked = set()
    try:
        with open(liveness_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                hook = entry.get("hook")
                if hook:
                    invoked.add(hook)
    except OSError:
        pass
    return invoked


# 裸路徑：command 以專案根變數或絕對路徑開頭，前面沒有直譯器宣告
_BARE_PATH_PREFIXES = ('$CLAUDE_PROJECT_DIR', '"$CLAUDE_PROJECT_DIR', "${CLAUDE_PROJECT_DIR", "/")


def _bare_path_registrations(settings: dict) -> list:
    """回傳 settings.json 中指向 `.claude/` 且沒有直譯器前綴的 hook command。

    裸路徑由 OS 依可執行位元與 shebang 決定如何執行：可執行位遺失時 hook 不執行，
    且 Claude Code 端沒有可見訊號。只掃 settings.json 本身（呼叫端須在併入
    dispatch registry 之前呼叫；registry 併入時一律為 uv run 形式）。
    """
    found = set()
    for event_entries in settings.get("hooks", {}).values():
        if not isinstance(event_entries, list):
            continue
        for group in event_entries:
            if not isinstance(group, dict):
                continue
            for entry in group.get("hooks", []):
                if not isinstance(entry, dict):
                    continue
                command = entry.get("command", "").strip()
                if ".claude/" in command and command.startswith(_BARE_PATH_PREFIXES):
                    found.add(command)
    return sorted(found)


def _bare_path_warning_sections(settings: dict) -> list:
    """把裸路徑註冊組成 additionalContext 段落；沒有裸路徑時回傳空 list。"""
    bare = _bare_path_registrations(settings)
    if not bare:
        return []
    lines = [
        "[hook-liveness-summary] settings.json 有 {} 筆 hook 註冊沒有直譯器前綴"
        "（裸路徑）。裸路徑依可執行位元與 shebang 執行，可執行位遺失時 hook "
        "不執行且沒有訊號：".format(len(bare))
    ]
    lines.extend("  - {}".format(c) for c in bare)
    lines.append(
        "處置：框架 hook 的註冊屬上游 settings.json，回報 framework issue 由主控方"
        "改為 `uv run --quiet $CLAUDE_PROJECT_DIR/<path>` 形式；consumer 不修改 settings.json。"
    )
    return ["\n".join(lines)]


def _report_bare_path_registrations(settings: dict, logger, input_data) -> None:
    """有裸路徑註冊時以 additionalContext 告知模型（PM-only：框架維運訊號）。"""
    sections = _bare_path_warning_sections(settings)
    if not sections:
        return
    report = "\n\n".join(sections)
    logger.warning(report)
    emit_hook_output(
        "SessionStart",
        additional_context=report,
        audience="pm_only",
        input_data=input_data,
    )


def main() -> int:
    logger = setup_hook_logging(HOOK_NAME)
    input_data = read_json_from_stdin(logger)  # SessionStart 常無 stdin，僅統一入口消費

    root = get_code_root()  # CR：settings.json、hook 檔、registry
    state_root = get_project_root()  # SR：liveness 目錄
    settings_path = root / ".claude" / "settings.json"
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        logger.info("讀取 settings.json 失敗，跳過本次彙整: {}".format(e))
        return 0

    # 裸路徑掃描須在併入 dispatch registry 之前：併入的條目一律為 uv run 形式，
    # 掃描對象是 settings.json 實際寫的註冊
    _report_bare_path_registrations(settings, logger, input_data)
    merge_dispatch_registry(settings, root, logger)
    registered = _registered_hook_names(settings)
    covered = _covered_by_run_hook_safely(root, registered)
    uncovered = registered - covered

    current_session_id = os.environ.get(ENV_SESSION_ID, "").strip()
    liveness_file = _most_recent_completed_liveness_file(
        state_root, current_session_id
    )
    if liveness_file is None:
        logger.info(
            "尚無可比對的 liveness 索引（首次啟用或前一 session 無任何 hook "
            "觸發），涵蓋 {} / 未涵蓋(無探針) {}".format(len(covered), len(uncovered))
        )
        if uncovered:
            logger.info("未涵蓋（無 liveness 探針）: {}".format(sorted(uncovered)))
    else:
        invoked = _invoked_hook_names(liveness_file)
        loaded = covered & invoked
        never_triggered = covered - invoked

        logger.info(
            "Liveness 彙整（比對來源: {}）：已載入 {} / 涵蓋範圍 {} / "
            "未涵蓋(無探針) {}".format(
                liveness_file.name, len(loaded), len(covered), len(uncovered)
            )
        )
        if never_triggered:
            logger.info(
                "本 session 從未觸發（涵蓋範圍內，可能只是對應事件未發生）: "
                "{}".format(sorted(never_triggered))
            )
        if uncovered:
            logger.info(
                "未涵蓋（無 liveness 探針，需另評估）: {}".format(sorted(uncovered))
            )

    return 0


if __name__ == "__main__":
    sys.exit(run_hook_safely(main, HOOK_NAME))

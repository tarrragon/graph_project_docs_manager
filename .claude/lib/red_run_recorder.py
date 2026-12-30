"""代理人跑出失敗的測試後，把紅燈的結構化欄位寫入該票的 Test Results（只寫第一次）。

寫入內容只有測試工具、測試檔路徑、結束碼、結尾統計行、pytest 失敗的測試名稱與例外
類別。票面會自動提交，命令全文與原始輸出可能帶密鑰或個人路徑，一律不寫、不記日誌。
沒有「失敗或錯誤數至少 1」的結尾統計行就不寫。

由 post-test-hook 在子代理人環境呼叫。要不要寫沿用分析先行檢查點的判定
（ticket_system.lib.analysis_section.pending_section）：實作票、驗收含測試、
Test Results 仍是 placeholder 時才寫，已有內容時不覆寫也不追加。

失敗語意：查不到票、票已結案、章節不需要寫、CLI 寫入失敗時都不寫並記日誌，不影響代理人。
"""

import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import List, NamedTuple, Optional

from lib import dispatch_tracker
from lib.bash_tool_response import EXIT_AUTO_COMMIT_FAILED
from lib.hook_ticket import find_ticket_file, parse_ticket_frontmatter
from lib.test_command_parse import (
    RUNNER_DART,
    RUNNER_FLUTTER,
    RUNNER_NPM,
    RUNNER_PYTEST,
    _FLUTTER_TEST_OPTIONS_WITH_VALUE,
    _PYTEST_OPTIONS_WITH_VALUE,
    find_test_invocations,
)

SECTION = "Test Results"
HEADING = "### 紅燈輸出（程式寫入）"
MAX_FAILED_TESTS = 10
CLI_TIMEOUT_SECONDS = 20
_TICKET_SKILL_DIR = Path(__file__).resolve().parents[1] / "skills" / "ticket"

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# 結尾統計行：整行 fullmatch 且失敗或錯誤數至少 1。字元集受限，整行可直接寫出。
_PYTEST_ITEM = (
    r"\d+ (?:failed|passed|skipped|deselected|xfailed|xpassed|warnings?|errors?|rerun"
    r"|subtests passed|subtests failed)"
)
_PYTEST_SUMMARY = re.compile(
    rf"(?:=+ )?{_PYTEST_ITEM}(?:, {_PYTEST_ITEM})* in \d+(?:\.\d+)?s"
    r"(?: \((?:\d+ days?, )?\d+:\d\d:\d\d\))?(?: =+)?"
)
_PYTEST_FAILED_COUNT = re.compile(r"(?<!\d)[1-9]\d* (?:failed|errors?|subtests failed)")
_DART_SUMMARY = re.compile(
    r"(?:\d+:)?\d+:\d\d \+\d+(?: ~\d+)? -[1-9]\d*: Some tests failed\."
)
_NPM_SUMMARIES = (
    # jest
    re.compile(
        r"(?:Tests|Test Suites):\s+[1-9]\d* failed(?:, \d+ (?:passed|skipped|todo|pending))*, \d+ total"
    ),
    # vitest
    re.compile(r"Tests\s+[1-9]\d* failed(?: \| \d+ (?:passed|skipped|todo))* \(\d+\)"),
    # mocha
    re.compile(r"[1-9]\d* failing"),
    # node:test
    re.compile(r"(?:#|ℹ) fail [1-9]\d*"),
)

_TEST_FILE_NAME = re.compile(
    r"test_[\w.-]*\.py|[\w.-]*_test\.(?:py|dart)|[\w.-]*\.(?:test|spec)\.[cm]?[jt]sx?"
    r"|tests?\.py|conftest\.py"
)
_PATH_CHARS = re.compile(r"[\w./~-]+")
_PYTEST_SHORT_LINE = re.compile(r"(FAILED|ERROR) (.+)")
_PYTEST_NODE_ID = re.compile(r"[\w./-]+\.py(?:::\w+)*")
_IDENTIFIER = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


class RedRun(NamedTuple):
    """可寫入票面的欄位；不含命令全文與原始輸出。"""

    tools: List[str]
    files: List[str]
    summary: str
    failed: List[str]


def _safe_path(value: str, root: Path) -> str:
    """checkout 內寫相對路徑（worktree 前綴一併去掉），在外只寫檔名。"""
    path = Path(value)
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(root.resolve())
        except (ValueError, OSError):
            return path.name
        if path.parts[:2] == (".claude", "worktrees"):
            path = Path(*path.parts[3:])
    elif value.startswith("~") or ".." in path.parts:
        return path.name
    return path.as_posix()


def _test_files(invocations, root: Path) -> List[str]:
    """命令中的測試檔引數；環境變數賦值、選項與選項的值都不取。"""
    options_with_value = _PYTEST_OPTIONS_WITH_VALUE | _FLUTTER_TEST_OPTIONS_WITH_VALUE
    files: List[str] = []
    for invocation in invocations:
        skip_value = False
        for token in invocation.statement:
            if skip_value or token.startswith("-") or "=" in token:
                skip_value = not skip_value and token in options_with_value
                continue
            value = token.split("::", 1)[0].split("[", 1)[0]
            if not (_PATH_CHARS.fullmatch(value) and _TEST_FILE_NAME.fullmatch(os.path.basename(value))):
                continue
            path = _safe_path(value, root)
            if path not in files:
                files.append(path)
    return files


def _summary_line(lines: List[str], tools: List[str]) -> Optional[str]:
    """最後一個「符合工具結尾格式且失敗或錯誤數至少 1」的行。"""
    for line in reversed(lines):
        if RUNNER_PYTEST in tools and _PYTEST_SUMMARY.fullmatch(line):
            if _PYTEST_FAILED_COUNT.search(line):
                return line
        if (RUNNER_FLUTTER in tools or RUNNER_DART in tools) and _DART_SUMMARY.fullmatch(line):
            return line
        if RUNNER_NPM in tools and any(p.fullmatch(line) for p in _NPM_SUMMARIES):
            return line
    return None


def _failed_test(line: str, root: Path) -> Optional[str]:
    """pytest 短摘要行轉成「狀態 測試名稱 - 例外類別」；參數值與訊息不取。"""
    match = _PYTEST_SHORT_LINE.fullmatch(line)
    if match is None:
        return None
    status, rest = match.groups()
    head = rest.split(" - ", 1)[0]
    message = ""
    if "[" in head:
        name = rest.split("[", 1)[0]
        # 參數值可能含 "] - "：恰好出現一次且其後沒有 "]"（參數的收尾括號）才認得出訊息起點
        tail = rest.partition("] - ")[2]
        if rest.count("] - ") == 1 and "]" not in tail:
            message = tail
    else:
        name = head
        message = rest[len(head) + 3:]
    if not _PYTEST_NODE_ID.fullmatch(name):
        return None
    file_part, separator, node = name.partition("::")
    entry = f"{status} {_safe_path(file_part, root)}{separator}{node}"
    error_class = message.split(":", 1)[0].strip()
    return f"{entry} - {error_class}" if _IDENTIFIER.fullmatch(error_class) else entry


def extract_red_run(command: str, output: str, root: Path) -> Optional[RedRun]:
    """從命令與輸出取出可寫入的欄位；沒有結尾統計行時回傳 None。"""
    invocations = find_test_invocations(command) or []
    tools = sorted({invocation.runner for invocation in invocations})
    lines = [line.strip() for line in _ANSI.sub("", output).splitlines()]
    summary = _summary_line(lines, tools)
    if summary is None:
        return None
    failed: List[str] = []
    if RUNNER_PYTEST in tools:
        for line in lines:
            entry = _failed_test(line, root)
            if entry and entry not in failed:
                failed.append(entry)
    return RedRun(tools, _test_files(invocations, root), summary, failed)


def _indented(lines) -> str:
    """縮排成程式碼區塊：內容不會被當成票面結構。"""
    return "\n".join("    " + line for line in lines)


def build_entry(red: RedRun, exit_code: int, now: datetime) -> str:
    """寫入 Test Results 的內容。"""
    code = str(exit_code)
    if exit_code == 0:
        code += "（命令經管線或接了後續命令，結束碼不代表測試結果）"
    parts = [
        HEADING,
        f"{now:%Y-%m-%d %H:%M:%S} 由 post-test-hook 寫入，只寫第一次失敗；綠燈結果由執行者補上。",
        f"測試工具：{'、'.join(red.tools)}",
        "測試檔：",
        _indented(red.files or ["（命令未指定測試檔）"]),
        f"結束碼：{code}",
        "結尾統計行：",
        _indented([red.summary]),
    ]
    if red.failed:
        shown = red.failed[:MAX_FAILED_TESTS]
        if len(red.failed) > len(shown):
            shown.append(f"另有 {len(red.failed) - len(shown)} 個未列出")
        parts += ["失敗的測試：", _indented(shown)]
    return "\n\n".join(parts)


def _ticket_needing_red_run(root: Path, agent_id: str, logger) -> Optional[str]:
    """代理人對應的票仍需要紅燈時回傳票號，否則記日誌並回傳 None。"""
    entry = dispatch_tracker.find_dispatch_by_agent_id(root, agent_id)
    ticket_id = (entry or {}).get("ticket_id")
    if not ticket_id:
        logger.info("red-run: 不寫入，agent_id 查不到對應的票: %s", agent_id)
        return None
    if entry.get("ticket_concluded_at"):
        logger.info("red-run: 不寫入，%s 已結案", ticket_id)
        return None
    path = find_ticket_file(ticket_id, root, logger)
    if path is None:
        logger.info("red-run: 不寫入，找不到票面: %s", ticket_id)
        return None
    if str(_TICKET_SKILL_DIR) not in sys.path:
        sys.path.insert(0, str(_TICKET_SKILL_DIR))
    from ticket_system.lib.analysis_section import SECTION_TEST_RESULTS, pending_section

    pending = pending_section(path, parse_ticket_frontmatter(path, logger) or {}, logger)
    if pending is None or pending[0] != SECTION_TEST_RESULTS:
        logger.info("red-run: 不寫入，%s 的 Test Results 已有內容或不需要紅燈", ticket_id)
        return None
    return ticket_id


def record_red_run(
    root: Path, agent_id: str, command: str, exit_code: int, output: str, logger
) -> bool:
    """把一次失敗的測試寫入代理人對應的票；有寫入回傳 True。"""
    red = extract_red_run(command, output, root)
    if red is None:
        logger.info("red-run: 不寫入，輸出沒有失敗的結尾統計行（結束碼 %d）", exit_code)
        return False
    ticket_id = _ticket_needing_red_run(root, agent_id, logger)
    if ticket_id is None:
        return False
    entry = build_entry(red, exit_code, datetime.now())
    try:
        result = subprocess.run(
            ["ticket", "track", "append-log", ticket_id, "--section", SECTION, entry],
            cwd=str(root), capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=CLI_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("red-run: %s 寫入失敗: %s", ticket_id, exc)
        sys.stderr.write(f"[post-test-hook] 紅燈輸出寫入 {ticket_id} 失敗: {exc}\n")
        return False
    if result.returncode not in (0, EXIT_AUTO_COMMIT_FAILED):
        detail = (result.stderr or result.stdout).strip()[:300]
        logger.warning("red-run: %s 寫入失敗，結束碼 %d: %s", ticket_id, result.returncode, detail)
        sys.stderr.write(f"[post-test-hook] 紅燈輸出寫入 {ticket_id} 失敗: {detail}\n")
        return False
    logger.info(
        "red-run: 已寫入 %s 的 Test Results，測試結束碼 %d，測試工具: %s",
        ticket_id, exit_code, "、".join(red.tools),
    )
    return True

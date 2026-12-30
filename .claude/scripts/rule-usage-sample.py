#!/usr/bin/env python3
"""抽樣 Claude Code 對話紀錄，統計自動載入規則的適用情形、守衛擋下與違規文字。

只輸出計數，不輸出對話內容、檔名與專案名。單位是一個對話紀錄檔（一個主線程
session 或一個子代理人）在期間內至少發生一次。期間以紀錄內的 timestamp 判定。

用法：
  python3 .claude/scripts/rule-usage-sample.py --since 2026-12-15 --until 2026-12-29
  加 --out <檔> 另存一份；--projects-dir 指定其他對話紀錄目錄。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from multiprocessing import Pool
from pathlib import Path

BLIND_SPOT_NOTE = (
    "限制：沒有守衛、也沒有文字特徵的規則（例如不續寫工具結果、發現即建票）量不到；"
    "本表沒有變化不代表這些規則沒有變差。"
)
FILE_KINDS = {
    "程式碼檔": re.compile(r"\.(?:py|jsx?|tsx?|dart|go|sh)$"),
    "測試檔": re.compile(
        r"(?:^|/)(?:test_[^/]*\.py|[^/]*_test\.(?:py|dart|go)|conftest\.py|[^/]*\.test\.[^/]+)$|(?:^|/)tests?/"
    ),
    "Markdown 檔": re.compile(r"\.md$"),
}
TEXT_MARKS = {
    "輸出含 emoji": re.compile("[\U0001F300-\U0001FAFF\u2705\u274C\u26A0]"),
    "輸出含道歉詞": re.compile("抱歉|對不起|不好意思"),  # i18n-exempt
    "輸出含禁用詞": re.compile("智能|文檔|數據|默認|代碼|視頻|軟件|硬件|信息"),  # i18n-exempt
    "輸出含無期限延後詞": re.compile("暫緩|以後再|之後再評估|待後續觀察"),  # i18n-exempt
}
COMMAND_MARKS = {
    "git commit 帶路徑或 -a": re.compile(r"git (?:-C \S+ )?commit\b[^\n;&|]*?(?: -- | --only\b| -o\b| -am?\b)"),
    "sort 或 uniq": re.compile(r"\|\s*(?:LC_ALL=C )?(?:sort|uniq)\b"),
    "sort 或 uniq 帶 LC_ALL=C": re.compile(r"LC_ALL=C (?:sort|uniq)\b"),
}
# 單獨一個讀檔命令才會觸發條件載入；接管線、串接、重導或 python 讀檔都不會
LOADING_COMMAND = re.compile(r"\s*(?:cat|head|tail|sed -n|grep)\b[^|;&\n>]*\Z")
READING_COMMAND = re.compile(r"\b(?:cat|head|tail|sed|grep|awk|python3?)\b")
PATH_TOKEN = re.compile(r"[\w./~-]+\.\w+")
RULE_REFERENCE = re.compile(r"\.claude/(?:references|skills|methodologies)/[\w./-]+\.md$")
DENIED_BY_HOOK = re.compile(r"PreToolUse:(\w+) hook error")
DENIAL_PREFIX_CHARS = 80
# 固定列出的項目：沒有發生也印 0，前後兩份報表才能逐列比對。「被守衛擋下：<工具>」依實際出現的工具加列
FIXED_MARKS = (
    *(f"會載入：{kind}" for kind in FILE_KINDS),
    *(f"可能載不到：{kind}" for kind in FILE_KINDS),
    "讀過按需層規則文件",
    "發生過對話壓縮",
    *COMMAND_MARKS,
    *TEXT_MARKS,
    "被守衛擋下",
)


def default_projects_dir(project_root: Path) -> Path:
    """Claude Code 以專案絕對路徑（非英數字元改為 -）命名對話紀錄目錄"""
    return Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(project_root))


def _parse_time(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None  # 沒有時間的紀錄不計入期間


def _touched_kinds(name: str, tool_input: dict) -> tuple[set[str], set[str], bool]:
    """回傳 (會觸發載入的檔案類別, 只以不觸發的方式提到的類別, 是否讀按需層規則文件)"""
    if name in ("Read", "Edit", "Write"):
        paths, loads = [str(tool_input.get("file_path") or "")], True
    elif name == "Bash":
        command = str(tool_input.get("command") or "")
        if not READING_COMMAND.search(command):
            return set(), set(), False
        paths, loads = PATH_TOKEN.findall(command), bool(LOADING_COMMAND.match(command))
    else:
        return set(), set(), False
    kinds = {kind for kind, pattern in FILE_KINDS.items() if any(pattern.search(p) for p in paths)}
    reads_reference = any(RULE_REFERENCE.search(p) for p in paths)
    return (kinds, set(), reads_reference) if loads else (set(), kinds, reads_reference)


def _tool_use_marks(block: dict) -> tuple[set[str], set[str]]:
    """回傳 (標記, 只以不觸發的方式提到的類別)"""
    name, tool_input = str(block.get("name")), block.get("input") or {}
    loaded, missed, reads_reference = _touched_kinds(name, tool_input)
    marks = {f"會載入：{kind}" for kind in loaded}
    if reads_reference:
        marks.add("讀過按需層規則文件")
    if name == "Bash":
        command = str(tool_input.get("command") or "")
        marks |= {label for label, pattern in COMMAND_MARKS.items() if pattern.search(command)}
    return marks, missed


def _result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, list):
        return "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return str(content or "")


def scan_transcript(path: Path, since: datetime, until: datetime) -> set[str] | None:
    """回傳該檔在期間內出現過的標記；期間內沒有任何工具呼叫時回傳 None"""
    marks: set[str] = set()
    missed: set[str] = set()
    active = False
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if '"timestamp"' not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue  # 寫入中斷的半行，略過不影響計數
            when = _parse_time(record.get("timestamp"))
            if when is None or not since <= when < until:
                continue
            if record.get("subtype") == "compact_boundary":
                marks.add("發生過對話壓縮")
            content = (record.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            for block in content:
                kind = block.get("type") if isinstance(block, dict) else None
                if kind == "text" and record.get("type") == "assistant":
                    marks |= {label for label, p in TEXT_MARKS.items() if p.search(str(block.get("text")))}
                elif kind == "tool_use":
                    active = True
                    new_marks, new_missed = _tool_use_marks(block)
                    marks |= new_marks
                    missed |= new_missed
                elif kind == "tool_result" and block.get("is_error"):
                    denied = DENIED_BY_HOOK.search(_result_text(block)[:DENIAL_PREFIX_CHARS])
                    if denied:
                        marks |= {"被守衛擋下", f"被守衛擋下：{denied.group(1)}"}
    if not active:
        return None
    marks |= {f"可能載不到：{kind}" for kind in missed if f"會載入：{kind}" not in marks}
    return marks


def _scan_job(job: tuple[Path, datetime, datetime]) -> tuple[str, set[str] | None]:
    path, since, until = job
    return ("sub" if "subagents" in path.parts else "main"), scan_transcript(path, since, until)


def collect(projects_dir: Path, since: datetime, until: datetime) -> tuple[Counter, dict[str, Counter]]:
    """回傳 (各角色單位數, {標記: 各角色單位數})"""
    jobs = [
        (path, since, until)
        for path in sorted(projects_dir.glob("**/*.jsonl"))
        if path.stat().st_mtime >= since.timestamp()
    ]
    units: Counter = Counter()
    counts: dict[str, Counter] = {}
    with Pool() as pool:
        for role, marks in pool.imap_unordered(_scan_job, jobs, 4):
            if marks is None:
                continue
            units[role] += 1
            for mark in marks:
                counts.setdefault(mark, Counter())[role] += 1
    return units, counts


def render(units: Counter, counts: dict[str, Counter], since: datetime, until: datetime) -> str:
    """輸出 Markdown；主線程與子代理人分欄"""
    def cell(mark: str, role: str) -> str:
        total, hit = units[role], counts.get(mark, Counter())[role]
        return f"{hit}（{100 * hit / total:.0f}%）" if total else "0"

    marks = [*FIXED_MARKS, *sorted(set(counts) - set(FIXED_MARKS))]
    lines = [
        f"期間：{since:%Y-%m-%d} 到 {until:%Y-%m-%d}（不含結束日，UTC）",
        f"單位數：主線程 {units['main']}、子代理人 {units['sub']}",
        "",
        "| 項目 | 主線程 | 子代理人 |",
        "|------|--------|----------|",
    ]
    lines += [f"| {mark} | {cell(mark, 'main')} | {cell(mark, 'sub')} |" for mark in marks]
    return "\n".join([*lines, "", BLIND_SPOT_NOTE, ""])


def _day(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def main(argv: list[str] | None = None) -> int:
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    parser = argparse.ArgumentParser(description="抽樣對話紀錄，只輸出計數")
    parser.add_argument("--since", type=_day, help="起始日 YYYY-MM-DD（UTC），預設結束日前 14 天")
    parser.add_argument("--until", type=_day, default=today + timedelta(days=1), help="結束日，不含當日；預設明天")
    parser.add_argument("--projects-dir", type=Path, default=default_projects_dir(Path.cwd()))
    parser.add_argument("--out", type=Path, help="另存結果的檔案")
    args = parser.parse_args(argv)
    since = args.since or args.until - timedelta(days=14)
    if not args.projects_dir.is_dir():
        sys.stderr.write(f"找不到對話紀錄目錄：{args.projects_dir}\n")
        return 2
    units, counts = collect(args.projects_dir, since, args.until)
    if not units:
        sys.stderr.write("期間內沒有對話紀錄，不輸出表格\n")
        return 1
    report = render(units, counts, since, args.until)
    sys.stdout.write(report)
    if args.out:
        args.out.write_text(report, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

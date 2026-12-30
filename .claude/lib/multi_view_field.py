"""Solution 章節 `key: value` 欄位行的定位與取值（單一定義）。

acceptance-gate 的 multi_view checker、`ticket complete` 的執行期警告與
`ticket track fix-multi-view-status` 共用本檔，避免讀取端與寫入端各自定位到
不同行。

只用標準函式庫：hook 的執行環境沒有 ticket 套件的相依；ticket 套件以檔案路徑
載入本檔（其套件名稱同為 `lib`）。合法值域不在本檔。
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_STATUS_SUBKEY = re.compile(r"^status[^\S\n]*[:：]", re.IGNORECASE)


def _load_markdown_sections():
    """依檔案路徑載入同目錄的 markdown_sections.py。"""
    path = Path(__file__).resolve().with_name("markdown_sections.py")
    spec = importlib.util.spec_from_file_location("_markdown_sections_for_fields", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_mask_fenced_lines = _load_markdown_sections().mask_fenced_lines


def _mask_hidden(section: str) -> str:
    """HTML 註解與 code fence 內容換成等長空白，索引與原文一一對應。"""
    uncommented = _HTML_COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), section)
    return _mask_fenced_lines(uncommented)


def _normalize(value: str) -> str:
    """小寫、去引號，n/a 與 na 視同 n_a。"""
    value = value.strip().strip("\"'`").lower()
    return "n_a" if value in ("n/a", "na") else value


def iter_field_lines(section: str, key: str = "multi_view_status") -> List[re.Match]:
    """依出現順序回傳全部欄位行。

    欄位行可帶 `-`／`*` 清單符號，冒號接受半形與全形，不分大小寫。
    group(1) 是縮排加清單符號，group(2) 是值；索引對應原文。
    冒號後為空時向下取值（巢狀 YAML 得到「子鍵: 值」），但不把標題行當成值，
    不越過下一個同名欄位行，也不越過被遮罩的內容。
    """
    escaped = re.escape(key)
    pattern = re.compile(
        rf"^([^\S\n]*(?:[-*][^\S\n]+)?){escaped}[^\S\n]*[:：]"
        rf"(?:[^\S\n]*|\s*\n[^\S\n]*(?!#{{1,6}}[^\S\n]))(?=\S)(?!(?:[-*][^\S\n]+)?{escaped}[^\S\n]*[:：])(.+?)[^\S\n]*$",
        re.MULTILINE | re.IGNORECASE,
    )
    masked = _mask_hidden(section)
    return [
        hit for hit in pattern.finditer(masked)
        if section[hit.start():hit.start(2)] == masked[hit.start():hit.start(2)]
    ]


def _is_status_value(text: str, allowed_values: Iterable[str]) -> bool:
    """整行是合法值，或 `status:` 子鍵加合法值；值的正規化與 effective_field 相同。"""
    return _normalize(_STATUS_SUBKEY.sub("", text.strip(), count=1)) in allowed_values


def iter_writable_fields(
    section: str, key: str = "multi_view_status", allowed_values: Iterable[str] = ()
) -> List[re.Match]:
    """依出現順序回傳全部欄位行供覆寫，含沒有值的行；整個 Match 就是要取代的範圍。

    值與欄位名同行時，範圍與 iter_field_lines 相同。值在下方時，只有緊接的下一行整行是合法值，
    或是 `status:` 子鍵加合法值（縮排與否都算），才連同那一行取代；其餘只含欄位名那一行，
    下方的內文、清單、分隔線、標題與其他子欄位都不屬於取代範圍。
    """
    valued = {hit.start(): hit for hit in iter_field_lines(section, key)}
    line = re.compile(
        rf"^([^\S\n]*(?:[-*][^\S\n]+)?){re.escape(key)}[^\S\n]*[:：][^\n]*$",
        re.MULTILINE | re.IGNORECASE,
    )
    fields = []
    for found in line.finditer(_mask_hidden(section)):
        hit = valued.get(found.start())
        # 沒有值而同行有註解的一部分：整行取代會刪掉註解的開頭或結尾，不列入
        if hit is None and section[found.start():found.end()] != found.group():
            continue
        gap = section[hit.start():hit.start(2)].count("\n") if hit else 0
        takes_value = hit is not None and (gap == 0 or (gap == 1 and _is_status_value(hit.group(2), allowed_values)))
        fields.append(hit if takes_value else found)
    return fields


def effective_field(section: str, key: str) -> Tuple[Optional[str], Optional[re.Match]]:
    """回傳生效值（最後一行，小寫、去引號）與其 Match；無欄位行回傳 (None, None)。"""
    hits = iter_field_lines(section, key)
    if not hits:
        return None, None
    return _normalize(hits[-1].group(2)), hits[-1]

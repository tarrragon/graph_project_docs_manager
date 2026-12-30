"""掃描型測試的清單：哪些測試檔在執行時列舉檔案，以及它們掃描哪些路徑。

這類測試的原始碼沒有被掃的檔名，依匯入與檔名提及的選檔找不到它們。清單放在 MANIFEST_PATH，
格式為 {測試檔路徑: [glob, ...]}；合併閘門與 test_subset 的命令入口據此加選。
本檔只解析與比對，不匯入 merge_gate；鍵是否屬於會被執行的套件由 merge_gate 檢查。
"""

import json
import os
import re

MANIFEST_PATH = ".claude/config/scan-tests.json"
# 核對現行清單的測試，本身也是掃描型：任何一支被加選，或清單檔有改動時一併加選
CHECK_TEST = ".claude/hooks/tests/test_current_scanning_list.py"
_UNSUPPORTED = set("?[]{}\\")


class ScanManifestError(ValueError):
    """清單格式錯誤，或鍵不是會被執行的測試檔。"""


def glob_to_regex(glob: str) -> "re.Pattern":
    """`**/` 為零或多層目錄，`*` 為單層內任意字元，其餘照字面。"""
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.+/)?")
            i += 3
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def _glob_problem(glob) -> str:
    """不合語法的原因；合法為空字串。寫法含糊的一律拒絕，不猜意思。"""
    if not isinstance(glob, str) or not glob:
        return "須為非空字串"
    if glob != glob.strip():
        return "首尾有空白"
    if _UNSUPPORTED & set(glob):
        return "不支援 ? [ ] { } 與反斜線"
    segments = glob.split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        return "須為 repo 相對路徑，不可有開頭或結尾的 /、連續的 /、. 或 .."
    if segments[-1] == "**" or any("**" in segment and segment != "**" for segment in segments):
        return "** 只能單獨成一層，且後面要接 /"
    return ""


def _reject_duplicates(pairs: list) -> dict:
    table = {}
    for key, value in pairs:
        if key in table:
            raise ScanManifestError(f"{MANIFEST_PATH} 的鍵重複：{key}")
        table[key] = value
    return table


def parse_manifest(text: str) -> dict:
    """解析清單，回傳 {測試檔路徑: (glob, ...)}；任何一處不合格式即拋 ScanManifestError。"""
    try:
        data = json.loads(text, object_pairs_hook=_reject_duplicates)
    except json.JSONDecodeError as exc:
        raise ScanManifestError(f"{MANIFEST_PATH} 不是合法的 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise ScanManifestError(f"{MANIFEST_PATH} 最外層須為物件")
    for path, globs in data.items():
        if not isinstance(globs, list) or not globs:
            raise ScanManifestError(f"{MANIFEST_PATH} 的 {path} 須為非空的 glob 清單")
        for glob in globs:
            problem = _glob_problem(glob)
            if problem:
                raise ScanManifestError(f"{MANIFEST_PATH} 的 {path} 有不合語法的 glob {glob!r}：{problem}")
    return {path: tuple(globs) for path, globs in data.items()}


def read_manifest(root: str) -> dict:
    """讀 root 下的清單；檔案不存在回空表（沒有宣告），讀取失敗或格式錯誤拋 ScanManifestError。"""
    try:
        with open(os.path.join(root, *MANIFEST_PATH.split("/")), encoding="utf-8") as fh:
            return parse_manifest(fh.read())
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise ScanManifestError(f"{MANIFEST_PATH} 讀取失敗：{exc}") from exc


def matching_paths(globs: tuple, paths: list) -> list:
    patterns = [glob_to_regex(glob) for glob in globs]
    return [path for path in paths if any(pattern.match(path) for pattern in patterns)]


def tests_scanning(manifest: dict, changed_paths: list) -> list:
    """掃描範圍含任一改動路徑的測試檔，排序；清單檔本身有改動時為清單內全部測試檔。"""
    if MANIFEST_PATH in changed_paths:
        return sorted(manifest)
    return sorted(path for path, globs in manifest.items() if matching_paths(globs, changed_paths))

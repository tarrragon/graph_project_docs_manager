"""核對現行的掃描型測試清單：鍵都會被閘門執行，每個 glob 都對得到受版控的檔。

清單寫錯時合併閘門退回全套件而不是漏選；本測試讓錯誤在同一次合併就紅燈。

閘門改動選檔規則時，hooks 套件靠「參照 0 檔」退回全套件，所以本檔不可成為閘門模組或清單檔的參照者：
模組以 importlib 載入而不寫匯入陳述式，內文不寫清單檔與閘門腳本的檔名，本檔檔名也不以閘門模組的名稱開頭。
"""

import importlib
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / ".claude/skills/worktree/scripts"
if not SCRIPTS.is_dir():
    pytest.skip("沒有安裝 worktree skill，沒有合併閘門可核對", allow_module_level=True)
pytest.importorskip("tomllib", reason="Python 3.11 起才有 tomllib，閘門以它讀套件的收集範圍")
for _path in (ROOT / ".claude", SCRIPTS):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from lib.framework_role import detect_pusher_role  # noqa: E402

gate = importlib.import_module("merge_gate")


def unmatched_globs(manifest: dict, tracked: list) -> list:
    return [f"{test}：{glob}" for test, globs in manifest.items() for glob in globs
            if not gate.matching_paths((glob,), tracked)]


def test_listed_tests_are_run_by_the_gate():
    assert gate.scan_manifest(str(ROOT)), "清單是空的，檢查本身失效"


@pytest.mark.skipif(detect_pusher_role(ROOT)[0] != "master", reason="部分路徑只存在於框架上游")
def test_every_glob_matches_a_tracked_file():
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True).stdout
    tracked = [raw.decode("utf-8", "surrogateescape") for raw in listed.split(b"\0") if raw]
    assert unmatched_globs(gate.scan_manifest(str(ROOT)), tracked) == []


def test_glob_without_match_is_detected():
    assert unmatched_globs({"t.py": ("docs/*.md", "nope/*.md")}, ["docs/a.md"]) == ["t.py：nope/*.md"]

#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""等指定名稱的 session 全部在本專案啟動後結束（主控以背景命令執行，結束時被喚醒）。

本專案的 session：session 檔的 cwd 等於或位於任一 checkout（主 checkout 與 linked worktree）之下。
session 檔位置、讀檔、名稱與行程存活的判定沿用 master_resume_hint.py。

結束碼：0 全部啟動；1 逾時；2 取不到 checkout 清單，或參數錯誤（argparse）。
"""
import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import master_resume_hint as mrh  # noqa: E402

# 8 小時：主控訊息間隔量測最長約 7 小時；逾時同樣會喚醒主控，主控可重跑
DEFAULT_TIMEOUT_SECONDS = 28800
DEFAULT_INTERVAL_SECONDS = 10
EXIT_READY = 0
EXIT_TIMEOUT = 1
EXIT_NO_CHECKOUT = 2


def checkout_paths(project_dir: Path) -> list[Path]:
    """本專案全部 checkout 的實體路徑；git 查詢失敗時回空清單。"""
    sys.path.insert(0, str(mrh.CLAUDE_DIR))
    from lib.git_utils import get_worktree_list

    return [Path(w["path"]).resolve() for w in get_worktree_list(cwd=str(project_dir))]


def session_name_in_project(path: Path, checkouts: list[Path], expected: list[str]) -> str | None:
    """單一 session 檔若是本專案內存活的指定 session 就回傳名稱，否則回傳 None。"""
    data = mrh.read_json_file(path)
    if data is None:
        return None
    name = mrh.name_of(data)
    cwd = data.get("cwd")
    # 空字串 resolve() 會變成目前目錄，視同格式不符
    if name not in expected or not isinstance(cwd, str) or not cwd:
        return None
    resolved = Path(cwd).resolve()
    if not any(resolved.is_relative_to(checkout) for checkout in checkouts):
        return None
    return name if mrh.is_alive_session(data) else None


def live_session_names(checkouts: list[Path], expected: list[str]) -> set[str] | None:
    """指定名稱中已在本專案啟動者；session 目錄列不出時回傳 None。"""
    try:
        files = [p for p in mrh.sessions_dir().iterdir() if p.suffix == ".json"]
    except OSError:
        # 不在此記錯：逾時訊息會寫明目錄讀不到
        return None
    names = (session_name_in_project(path, checkouts, expected) for path in files)
    return {name for name in names if name is not None}


def missing(expected: list[str], found: set[str] | None) -> list[str]:
    """依 expected 順序列出沒找到的名稱；found 為 None 時全部算缺少。"""
    return [name for name in expected if name not in (found or set())]


def wait_for_sessions(checkouts: list[Path], names: list[str], timeout: float, interval: float) -> int:
    """輪詢到全部啟動或逾時，輸出結果並回傳結束碼。"""
    deadline = time.monotonic() + timeout
    while True:
        found = live_session_names(checkouts, names)
        absent = missing(names, found)
        if not absent:
            print(f"[wait_sessions] 已全部啟動：{'、'.join(names)}")
            return EXIT_READY
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            note = "" if found is not None else f"（session 目錄讀不到：{mrh.sessions_dir()}）"
            sys.stderr.write(f"[wait_sessions] 逾時 {timeout:g} 秒，尚未啟動：{'、'.join(absent)}{note}\n")
            return EXIT_TIMEOUT
        time.sleep(min(interval, remaining))


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="等指定名稱的 session 全部在本專案啟動")
    parser.add_argument("names", nargs="+", help="session 名稱")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS, help="最多等待秒數")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_SECONDS, help="查詢間隔秒數")
    parser.add_argument(
        "--project-dir",
        default=os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd(),
        help="本專案目錄（預設 CLAUDE_PROJECT_DIR，沒有則目前目錄）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    checkouts = checkout_paths(Path(args.project_dir))
    if not checkouts:
        sys.stderr.write(f"[wait_sessions] 取不到本專案的 checkout 清單：{args.project_dir}\n")
        return EXIT_NO_CHECKOUT
    names = list(dict.fromkeys(args.names))
    return wait_for_sessions(checkouts, names, args.timeout, args.interval)


if __name__ == "__main__":
    sys.exit(main())

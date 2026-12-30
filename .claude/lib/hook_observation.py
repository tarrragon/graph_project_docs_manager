#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hook 每日訊號與會擋計數，以及只記錄不擋的觀察名單

由 lib/hook_logging.run_hook_safely 的共用收尾使用。只用標準函式庫（部分 hook 的
dependencies 為空），模組層不匯入 hook_logging（避免循環）。

定義:
  會擋: 結束碼 2、hookSpecificOutput.permissionDecision 為 deny、頂層 decision 為 block/deny
  訊號: 會擋，或有 additionalContext、systemMessage、permissionDecision 為 ask、非 JSON 文字

查詢:
  uv run --no-project .claude/lib/hook_observation.py --since YYYYMMDD --until YYYYMMDD [--hook 名稱]
"""

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "hook-observation.json"
COUNTS_SUBDIR = "_counts"
# 最長觀察期 8 週加餘裕
COUNTS_RETENTION_DAYS = 90
SMOKE_SESSION_ID = "_smoke_test"

_DATE_FORMAT = "%Y%m%d"
_FILE_PREFIX = "counts-"
_EXIT_BLOCK = 2


def _warn(message: str) -> None:
    try:
        sys.stderr.write("[hook-observation] {}\n".format(message))
    except Exception:  # stderr 不可寫：沒有其他回報管道，不得改變呼叫端判定
        pass


def load_observed(path: Optional[Path] = None) -> frozenset:
    """回傳觀察名單；檔案不存在為空，讀不到或格式錯誤視為空名單（守衛照常判定）"""
    path = path if path is not None else CONFIG_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        names = data.get("observe") if isinstance(data, dict) else None
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError("observe 鍵缺少或不是字串清單")
        return frozenset(names)
    except FileNotFoundError:
        return frozenset()
    except Exception as e:  # 在守衛主函式之前執行，任何例外外拋都會讓守衛不執行
        _warn("觀察名單讀取失敗，視為空名單（守衛照常判定）: {}".format(e))
        return frozenset()


class _Stream:
    """stdout/stderr 的代理。攔截期間保留寫入內容（tee 時同時照常輸出）；
    release() 之後直接轉交原串流，使攔截期間建立的 logging handler 仍寫得出去。
    主函式執行期間 isinstance / is 比較看到的是本代理，不是原串流。"""

    def __init__(self, target, tee: bool):
        self._target = target
        self._tee = tee
        self._released = False
        self._parts = []  # type: List[str]

    def write(self, text):
        # 非字串交給原串流照原樣拋錯，不記錄（記了會在合併時拋第二次）
        if self._released or not isinstance(text, str):
            return self._target.write(text)
        written = self._target.write(text) if self._tee else len(text)
        self._parts.append(text)
        return written

    # with 走型別查找，__getattr__ 轉交不到
    def __enter__(self):
        self._target.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._target.__exit__(exc_type, exc, tb)

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def flush(self):
        if self._tee or self._released:
            self._target.flush()

    def release(self) -> str:
        self._released = True
        return "".join(self._parts)

    def __getattr__(self, name):
        return getattr(self._target, name)


class OutputCapture:
    """包住 hook 主函式。未觀察時只記錄 stdout（照常輸出）；觀察中 stdout 與 stderr 攔下不輸出。"""

    def __init__(self, observed: bool):
        self.observed = observed
        self.stdout_text = ""
        self.stderr_text = ""
        self._saved = None
        self._out = None  # type: Optional[_Stream]
        self._err = None  # type: Optional[_Stream]

    def __enter__(self):
        self._saved = (sys.stdout, sys.stderr)
        # 串流為 None（fd 已關閉）時 print 靜默略過；代理它會變成拋例外
        if sys.stdout is not None:
            self._out = _Stream(sys.stdout, tee=not self.observed)
            sys.stdout = self._out
        if self.observed and sys.stderr is not None:
            self._err = _Stream(sys.stderr, tee=False)
            sys.stderr = self._err
        return self

    def __exit__(self, exc_type, exc, tb):
        # 主函式自行換掉串流時不換回，與沒有攔截時相同
        if self._out is not None:
            if sys.stdout is self._out:
                sys.stdout = self._saved[0]
            self.stdout_text = self._out.release()
        if self._err is not None:
            if sys.stderr is self._err:
                sys.stderr = self._saved[1]
            self.stderr_text = self._err.release()
        # 故障不屬判定輸出：攔下的內容補印後讓例外往外走
        if self.observed and exc_type is not None and not issubclass(exc_type, SystemExit):
            for stream, text in ((self._saved[0], self.stdout_text),
                                 (self._saved[1], self.stderr_text)):
                try:
                    if text:
                        stream.write(text)
                except Exception as e:  # 補印失敗不得蓋掉原本的例外
                    _warn("攔下內容補印失敗: {}".format(e))
        return False


def classify(exit_code: int, stdout_text: str) -> Tuple[bool, bool]:
    """回傳 (signal, would_block)"""
    would_block = exit_code == _EXIT_BLOCK
    text = stdout_text.strip()
    try:
        obj = json.loads(text) if text else {}
    except (ValueError, RecursionError):  # 巢狀過深比照非 JSON 文字
        obj = None
    if not isinstance(obj, dict):
        return True, would_block
    hso = obj.get("hookSpecificOutput")
    hso = hso if isinstance(hso, dict) else {}
    decision = hso.get("permissionDecision")
    would_block = would_block or decision == "deny" or obj.get("decision") in ("block", "deny")
    signal = bool(would_block or decision == "ask"
                  or hso.get("additionalContext") or obj.get("systemMessage"))
    return signal, would_block


def _counts_dir(log_root: Path) -> Path:
    return Path(log_root) / ".claude" / "hook-logs" / COUNTS_SUBDIR


def _remove_expired(counts_dir: Path, now: datetime) -> None:
    cutoff = (now - timedelta(days=COUNTS_RETENTION_DAYS)).strftime(_DATE_FORMAT)
    for path in counts_dir.glob(_FILE_PREFIX + "*.jsonl"):
        if path.stem[len(_FILE_PREFIX):] < cutoff:
            try:
                path.unlink()
            except FileNotFoundError:  # 並行的另一支 hook 已刪除
                pass


def record(log_root: Path, hook_name: str, session_id: str,
           signal: bool, would_block: bool, observed: bool) -> None:
    """有訊號時追加一行當日計數；寫入失敗只寫 stderr"""
    if not signal:
        return
    now = datetime.now()
    entry = {"ts": now.isoformat(), "hook": hook_name, "session_id": session_id,
             "would_block": would_block, "observed": observed}
    test_run = os.environ.get("HOOK_LIVENESS_TEST_RUN")
    if test_run:
        entry["test_run"] = test_run
    try:
        counts_dir = _counts_dir(log_root)
        counts_dir.mkdir(parents=True, exist_ok=True)
        path = counts_dir / "{}{}.jsonl".format(_FILE_PREFIX, now.strftime(_DATE_FORMAT))
        is_new = not path.exists()
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if is_new:
            _remove_expired(counts_dir, now)
    except OSError as e:
        _warn("計數寫入失敗（hook={}）: {}".format(hook_name, e))


def summarize(log_root: Path, since: str, until: str,
              hook: Optional[str] = None) -> Dict[Tuple[str, str], List[int]]:
    """回傳 {(日期, hook): [訊號, 會擋, 觀察中會擋]}；略過測試與冒煙測試的行"""
    totals = {}  # type: Dict[Tuple[str, str], List[int]]
    for path in sorted(_counts_dir(log_root).glob(_FILE_PREFIX + "*.jsonl")):
        date = path.stem[len(_FILE_PREFIX):]
        if not since <= date <= until:
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as e:
            _warn("計數檔讀取失敗 {}: {}".format(path.name, e))
            continue
        for number, line in enumerate(lines, 1):
            try:
                row = json.loads(line)
                name, would_block = row["hook"], bool(row["would_block"])
                if row.get("test_run") or row.get("session_id") == SMOKE_SESSION_ID:
                    continue
                if hook is not None and name != hook:
                    continue
                total = totals.setdefault((date, name), [0, 0, 0])
                total[0] += 1
                total[1] += would_block
                total[2] += would_block and bool(row.get("observed"))
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                _warn("略過壞行 {}（第 {} 行）: {}".format(path.name, number, e))
    return totals


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    today = datetime.now().strftime(_DATE_FORMAT)
    parser = argparse.ArgumentParser(description="查詢 hook 每日訊號與會擋計數")
    parser.add_argument("--since", default=today, help="起日 YYYYMMDD（預設當日）")
    parser.add_argument("--until", default=today, help="迄日 YYYYMMDD（預設當日）")
    parser.add_argument("--hook", help="只列指定 hook 名稱")
    args = parser.parse_args(argv)

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from lib.hook_logging import _default_log_root

    totals = summarize(_default_log_root(), args.since, args.until, args.hook)
    print("\t".join(["日期", "hook", "訊號", "會擋", "觀察中會擋"]))
    for (date, name), counts in sorted(totals.items()):
        print("\t".join([date, name] + [str(c) for c in counts]))
    return 0


if __name__ == "__main__":
    sys.exit(main())

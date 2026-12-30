#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""SessionStart source diagnostic hook.

Records SessionStart event source field for /resume bg session verification.
Pure observer: never blocks session startup, dual-channel failure logging.

為何需要: 多 session 接續判讀與看板要知道每個 session 最近一次啟動是 startup、resume、clear 或 compact，沒有這份日誌就無從分辨。
來源: CHANGELOG 1.35.0
對應規則: .claude/skills/multi-session-orchestration/references/line-continuity.md〈1. 資料來源〉
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib import get_hook_log_dir  # noqa: E402


def main() -> int:
    log_dir = get_hook_log_dir("session-source-diagnostic")
    log_file = log_dir / "diagnostic.log"
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        source = payload.get("source", "<missing>")
        session_id = (payload.get("session_id", "<missing>") or "")[:8]
        ts = datetime.now().isoformat(timespec="seconds")
        log_dir.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] source={source} session_id={session_id}\n")
    except Exception as exc:
        sys.stderr.write(f"[session-source-diagnostic-hook] error: {exc}\n")
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            with log_file.open("a", encoding="utf-8") as f:
                f.write(f"[{datetime.now().isoformat(timespec='seconds')}] ERROR: {exc}\n")
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

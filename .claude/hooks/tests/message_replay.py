"""從實際輸出取出處置命令，餵給已註冊的 Bash PreToolUse 守衛鏈（測試輔助，非 hook）。

用法：先讓被測程式真的印出訊息，再把該輸出交給 replay_message；不要拿訊息常數代替，
處置命令可能在執行時才組出來。守衛收到的是字串，本模組不執行取出的命令。
"""

import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

FRAMEWORK_ROOT = Path(__file__).resolve().parents[3]
_ROOT_VAR = "$CLAUDE_PROJECT_DIR"
_GUARD_TIMEOUT_SECONDS = 120
# 訊息裡會出現的命令字；前面可有清單符號、提示符與環境變數賦值
_COMMAND_LINE = re.compile(
    r"^\s*(?:[-*]\s+|\d+[.)]\s+)?(?:\$\s+)?"
    r"(\(?(?:[A-Z_][A-Z0-9_]*=\S+\s+)*(?:git|cd|uv|ticket|rm|mv|cp|mkdir)\s.*)$")
_INLINE_CODE = re.compile(r"`((?:[A-Z_][A-Z0-9_]*=\S+\s+)*(?:git|cd|uv|ticket|rm|mv|cp|mkdir)\s[^`]*)`")
_TRAILING_COMMENT = re.compile(r"\s+#\s.*$")
_PLACEHOLDER = re.compile(r"<[^<>\s]+>")
# 同一句處置對兩種身分的結果可能相反，因此都要跑
IDENTITIES: Dict[str, dict] = {
    "主線程": {},
    "代理人": {"agent_id": "message-replay", "agent_type": "basil-hook-architect"},
}


@dataclass(frozen=True)
class Blocked:
    identity: str
    command: str
    reason: str


def extract_commands(output: str, placeholders: Optional[Dict[str, str]] = None) -> List[str]:
    """依出現順序取出行首命令與行內程式碼命令；取不到或仍有未代換的佔位符時拋 ValueError。"""
    commands: List[str] = []
    for line in output.splitlines():
        match = _COMMAND_LINE.match(line)
        found = [match.group(1)] if match else _INLINE_CODE.findall(line)
        commands.extend(_TRAILING_COMMENT.sub("", command).strip() for command in found)
    if not commands:
        raise ValueError("輸出中取不到命令，重放沒有意義:\n" + output)
    for name, value in (placeholders or {}).items():
        commands = [command.replace(name, value) for command in commands]
    leftover = [command for command in commands if _PLACEHOLDER.search(command)]
    if leftover:
        raise ValueError("佔位符未代換: {}".format(leftover))
    return commands


def _guard_argvs() -> List[List[str]]:
    """settings.json 中 matcher 涵蓋 Bash 的 PreToolUse 註冊，照註冊的命令啟動。"""
    settings = json.loads((FRAMEWORK_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    argvs = [
        shlex.split(hook["command"].replace(_ROOT_VAR, shlex.quote(str(FRAMEWORK_ROOT))))
        for group in settings["hooks"]["PreToolUse"]
        if re.fullmatch(group.get("matcher") or ".*", "Bash")
        for hook in group["hooks"]
    ]
    if not argvs:
        raise ValueError("settings.json 沒有涵蓋 Bash 的 PreToolUse 註冊")
    return argvs


def _block_reason(argv: List[str], payload: dict, repo: Path) -> Optional[str]:
    env = {k: v for k, v in os.environ.items() if k != "HOOK_TEST_ISOLATION"}
    env["CLAUDE_PROJECT_DIR"] = str(repo)
    proc = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True,
                          cwd=str(repo), env=env, timeout=_GUARD_TIMEOUT_SECONDS)
    if proc.returncode not in (0, 2):
        raise RuntimeError("守衛沒有完成判定 rc={}: {}".format(proc.returncode, proc.stderr))
    decision = {}
    if proc.stdout.strip().startswith("{"):
        decision = json.loads(proc.stdout).get("hookSpecificOutput") or {}
    if decision.get("permissionDecision") == "deny":
        return str(decision.get("permissionDecisionReason", ""))
    return proc.stderr if proc.returncode == 2 else None


def replay_commands(commands: List[str], repo: Path) -> List[Blocked]:
    """每個命令以兩種身分餵給守衛鏈，回傳被擋的項目；repo 為讀者所在的主 checkout。"""
    blocked = []
    for command in commands:
        for identity, fields in IDENTITIES.items():
            payload = {"session_id": "message-replay", "hook_event_name": "PreToolUse",
                       "tool_name": "Bash", "tool_input": {"command": command},
                       "cwd": str(repo), **fields}
            for argv in _guard_argvs():
                reason = _block_reason(argv, payload, repo)
                if reason is not None:
                    blocked.append(Blocked(identity, command, reason))
    return blocked


def replay_message(output: str, repo: Path,
                   placeholders: Optional[Dict[str, str]] = None) -> List[Blocked]:
    return replay_commands(extract_commands(output, placeholders), repo)

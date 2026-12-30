"""產品碼不得直接使用 Windows 沒有的介面。

以 AST 找出直接取用的屬性與匯入。`getattr(os, "O_NOFOLLOW", 0)` 這類寫法不是屬性節點，
包在 try 內且接住 AttributeError（匯入為 ImportError）的也視為已處理，兩者都不列。
其餘須在 PLATFORM_BRANCHED 登記：該檔有平台分支，Windows 走不到那一行。
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]

POSIX_ONLY_ATTRS = {
    "os": {
        "killpg", "getpgid", "getpgrp", "setpgid", "setsid", "fork", "getuid", "geteuid", "getgid", "getegid",
        "getloadavg", "fchmod", "chown", "uname", "mkfifo", "statvfs", "O_NOFOLLOW", "O_NONBLOCK", "WNOHANG",
    },
    "signal": {
        "SIGKILL", "SIGALRM", "SIGHUP", "SIGQUIT", "SIGUSR1", "SIGUSR2", "SIGCHLD", "alarm", "setitimer",
        "pthread_sigmask",
    },
}
POSIX_ONLY_MODULES = {"fcntl", "resource", "pwd", "grp", "termios", "tty", "pty", "syslog"}

# 檔案 -> (允許的名稱, 該檔平台分支的字面, 理由)
PLATFORM_BRANCHED = {
    ".claude/hooks/hook-dispatcher.py": (
        {"signal.SIGALRM", "signal.setitimer"}, 'hasattr(signal, "SIGALRM")', "沒有 SIGALRM 時改由執行緒計時"),
    ".claude/lib/dispatch_tracker.py": (
        {"fcntl"}, 'if sys.platform == "win32":', "Windows 分支改用 msvcrt"),
    ".claude/lib/pm_registry.py": (
        {"fcntl"}, 'if sys.platform == "win32":', "Windows 分支改用 msvcrt"),
    ".claude/lib/git_utils.py": (
        {"os.killpg"}, 'if not hasattr(os, "killpg"):', "沒有行程群組時改用 taskkill"),
    ".claude/lib/slot_gate.py": (
        {"os.getuid", "os.getloadavg"}, "if _is_windows():", "Windows 略過擁有者檢查；負載另以 hasattr 判斷"),
    ".claude/scripts/orphan-test-procs.py": (
        {"os.getuid", "os.getpgrp", "os.killpg", "signal.SIGKILL"}, 'if sys.platform == "win32":',
        "main 在 Windows 直接以 2 結束"),
    ".claude/scripts/run-with-timeout.py": (
        {"os.killpg", "os.getuid", "os.O_NOFOLLOW", "signal.SIGKILL"}, 'if sys.platform == "win32":',
        "main 在 Windows 直接執行命令，不建程序群組、不登記"),
    ".claude/skills/ticket/ticket_system/commands/claim_verification.py": (
        {"os.getpgid", "os.killpg", "signal.SIGKILL"}, 'if not hasattr(os, "killpg"):', "沒有行程群組時改用 taskkill"),
}


def _caught(handlers: list[ast.ExceptHandler]) -> set[str]:
    names = set()
    for handler in handlers:
        types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        names |= {"Exception" if t is None else getattr(t, "id", getattr(t, "attr", "")) for t in types}
    return names


def _imported(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name.split(".")[0] for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.module:
        return [node.module.split(".")[0], *(f"{node.module}.{alias.name}" for alias in node.names)]
    return []


def posix_only_uses(source: str) -> set[str]:
    """回傳直接使用的 POSIX 專屬名稱，例如 {"os.killpg", "fcntl"}。"""
    found: set[str] = set()
    dotted = {f"{module}.{name}" for module, names in POSIX_ONLY_ATTRS.items() for name in names}

    def visit(node: ast.AST, caught: frozenset[str]) -> None:
        if isinstance(node, ast.Try):
            for child in node.body:
                visit(child, caught | _caught(node.handlers))
            for child in (*node.handlers, *node.orelse, *node.finalbody):
                visit(child, caught)
            return
        anything = caught & {"Exception", "BaseException"}
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            name = f"{node.value.id}.{node.attr}"
            if name in dotted and not anything and "AttributeError" not in caught:
                found.add(name)
        if not anything and not caught & {"ImportError", "ModuleNotFoundError"}:
            found.update(n for n in _imported(node) if n in POSIX_ONLY_MODULES | dotted)
        for child in ast.iter_child_nodes(node):
            visit(child, caught)

    visit(ast.parse(source), frozenset())
    return found


def _product_files() -> list[str]:
    listed = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".claude"],
        capture_output=True, check=True,
    ).stdout.decode("utf-8").split("\0")
    return [
        p for p in listed
        if p.endswith(".py") and "/tests/" not in p and "/archived/" not in p
        and Path(p).name != "conftest.py" and (ROOT / p).is_file()
    ]


def test_product_code_has_no_unregistered_posix_only_use():
    files = _product_files()
    assert len(files) > 100, "掃描範圍幾乎是空的，檢查失去鑑別力"
    unregistered = {}
    for path in files:
        allowed = PLATFORM_BRANCHED.get(path, (set(), "", ""))[0]
        extra = posix_only_uses((ROOT / path).read_text(encoding="utf-8")) - allowed
        if extra:
            unregistered[path] = sorted(extra)
    assert not unregistered, (
        "下列檔案直接使用 Windows 沒有的介面。改用 getattr、hasattr 或 try/except 處理；"
        f"已有平台分支時在 PLATFORM_BRANCHED 登記：{unregistered}"
    )


@pytest.mark.parametrize("path", sorted(PLATFORM_BRANCHED))
def test_registered_file_has_platform_branch(path):
    """登記項與現況一致：名稱仍有使用、平台分支的字面仍在、理由不是空的。"""
    allowed, branch, reason = PLATFORM_BRANCHED[path]
    source = (ROOT / path).read_text(encoding="utf-8")
    assert posix_only_uses(source) == allowed
    assert branch in source
    assert reason


@pytest.mark.parametrize(
    "source, expected",
    [
        ("import os\nos.killpg(1, 9)\n", {"os.killpg"}),
        ("import os\nflags = os.O_RDONLY | os.O_NOFOLLOW\n", {"os.O_NOFOLLOW"}),
        ("import signal\nHANDLED = (signal.SIGHUP,)\n", {"signal.SIGHUP"}),
        ("import fcntl\n", {"fcntl"}),
        ("def f():\n    from pwd import getpwuid\n", {"pwd"}),
        ("from signal import SIGKILL\n", {"signal.SIGKILL"}),
        ("import os\ntry:\n    os.getloadavg()\nexcept OSError:\n    pass\n", {"os.getloadavg"}),
        ("import os\ntry:\n    pass\nexcept AttributeError:\n    os.killpg(1, 9)\n", {"os.killpg"}),
    ],
)
def test_detector_catches_direct_use(source, expected):
    assert posix_only_uses(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        'import os\nflags = getattr(os, "O_NOFOLLOW", 0)\n',
        "try:\n    import fcntl\nexcept ImportError:\n    fcntl = None\n",
        "import os\ntry:\n    os.getloadavg()\nexcept (OSError, AttributeError):\n    pass\n",
        'import os\nos.kill(1, 15)\n"os.killpg"\n',
    ],
)
def test_detector_ignores_handled_use(source):
    """對照：已處理的寫法與字串不列。"""
    assert posix_only_uses(source) == set()

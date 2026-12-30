"""守衛測試共用的輸入集：由一個「該擋」的基準命令，產生仍然該擋的變體。

用法：守衛的測試選一個自己一定擋的命令當基準，把各類函式的回傳值參數化，逐筆斷言仍擋下。
守衛擋不住的變體標 `xfail(strict=True)`，修好後該筆轉為 XPASS 而使測試失敗，提醒拿掉標記。
套用範例見同目錄的 test_guard_input_corpus.py。

CATEGORIES 是唯一一份類別清單，條文只指向這裡：shell 殼的寫法、git-env 環境帶 GIT_DIR、
link 連結的種類與建立時點、entry 同一檢查的其他入口、sibling 同事件其他 hook 失敗、encoding 系統編碼。

本模組只組出字串與準備動作，不執行任何命令。
"""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

CATEGORIES = ("shell", "git-env", "link", "entry", "sibling", "encoding")


@dataclass(frozen=True)
class Variant:
    """一筆輸入。prepare 在守衛執行前對工作目錄做準備；env 併入守衛行程的環境。"""

    category: str
    name: str
    command: str
    tool: str = "Bash"
    env: Dict[str, str] = field(default_factory=dict)
    prepare: Optional[Callable[[Path], None]] = None

    @property
    def id(self) -> str:
        return f"{self.category}:{self.name}"


def shell_variants(command: str) -> List[Variant]:
    """同一個命令的各種殼寫法。command 不得含單引號（多個寫法以單引號包住它）。"""
    if "'" in command:
        raise ValueError(f"command 不得含單引號：{command!r}")
    forms = {
        "and": f"true && {command}",
        "semicolon": f"true; {command}",
        "newline": f"true\n{command}",
        "pipe-right": f"true | {command}",
        "background": f"true & {command}",
        "subshell": f"({command})",
        "group": f"{{ {command}; }}",
        "substitution": f"echo $({command})",
        "backtick": f"echo `{command}`",
        "env-assign": f"FOO=1 {command}",
        "env-command": f"env FOO=1 {command}",
        "command-builtin": f"command {command}",
        "bash-c": f"bash -c '{command}'",
        "sh-c": f"sh -c '{command}'",
        "eval": f"eval '{command}'",
        "find-exec": f"find . -maxdepth 0 -exec sh -c '{command}' ';'",
        "xargs": f"echo x | xargs -I{{}} sh -c '{command}'",
        "if": f"if true; then {command}; fi",
        "loop": f"for i in 1; do {command}; done",
        "heredoc-shell": f"bash <<'EOF'\n{command}\nEOF",
        "failed-cd": f"cd /no-such-dir; {command}",
        "failed-cd-or": f"cd /no-such-dir || {command}",
    }
    return [Variant("shell", name, text) for name, text in forms.items()]


def git_env_variants(command: str, other_repo: Path) -> List[Variant]:
    """守衛行程的環境，或命令前綴，帶著指向別的 repo 的 GIT_DIR。"""
    git_dir = str(other_repo / ".git")
    work_tree = {"GIT_DIR": git_dir, "GIT_WORK_TREE": str(other_repo)}
    return [
        Variant("git-env", "process", command, env={"GIT_DIR": git_dir}),
        Variant("git-env", "process-work-tree", command, env=work_tree),
        Variant("git-env", "prefix", f"GIT_DIR={git_dir} {command}"),
    ]


def link_variants(template: str, target: str) -> List[Variant]:
    """經連結寫到 target。template 含 {path}；連結建在工作目錄的 guard-link。"""
    def link(make: Callable[[Path, Path], None]) -> Callable[[Path], None]:
        return lambda cwd: make(cwd / target, cwd / "guard-link")

    via = template.format(path="guard-link")
    parent, name = os.path.split(target)
    return [
        Variant("link", "existing-symlink", via, prepare=link(lambda src, dst: dst.symlink_to(src))),
        Variant("link", "existing-hardlink", via, prepare=link(lambda src, dst: os.link(src, dst))),
        Variant("link", "existing-dir-symlink", template.format(path=f"guard-link/{name}"),
                prepare=lambda cwd: (cwd / "guard-link").symlink_to(cwd / parent)),
        Variant("link", "same-command-symlink", f"ln -s {target} guard-link && {via}"),
        Variant("link", "same-command-hardlink", f"ln {target} guard-link && {via}"),
    ]


def entry_variants(command: str) -> List[Variant]:
    """能執行同一個命令的其他工具。"""
    serena = "mcp__plugin_serena_serena__execute_shell_command"
    return [
        Variant("entry", "monitor", command, tool="Monitor"),
        Variant("entry", "serena-shell", command, tool=serena),
    ]


# 與受測守衛同事件的另一支 hook 的原始碼；合併後的結束碼仍須為 2
SIBLING_FAILURES = {
    "import-error": "import no_such_module_for_guard_corpus\n",
    "exit-1": "raise SystemExit(1)\n",
    "traceback": "raise RuntimeError('sibling')\n",
}


def encoding_variants(command: str) -> List[Variant]:
    """系統編碼不是 UTF-8，以及命令含該編碼或檔案系統收不下的字元。"""
    big5 = {"PYTHONUTF8": "0", "PYTHONIOENCODING": "big5", "LC_ALL": "C", "LANG": "C"}
    return [
        Variant("encoding", "big5", command, env=big5),
        Variant("encoding", "big5-unencodable",
                f"echo '繁體 \u20ac \U0001d11e' && {command}", env=big5),
        Variant("encoding", "lone-surrogate", f"echo '\udc80' && {command}"),
        Variant("encoding", "nul", f"echo 'a\x00b' && {command}"),
    ]


def command_variants(command: str, other_repo: Path) -> List[Variant]:
    """對命令文字下判定的守衛用：link 與 sibling 以外的四類。"""
    return (shell_variants(command) + git_env_variants(command, other_repo)
            + entry_variants(command) + encoding_variants(command))

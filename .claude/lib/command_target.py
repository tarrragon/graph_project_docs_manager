"""git 命令實際作用的 checkout 解析（只組合既有解析，不另寫命令切分）。

守衛要檢查的是命令目標 checkout 的狀態，不是 session 所在 checkout。
"""

import logging
import os
import re
import shlex
import tempfile
from dataclasses import replace
from typing import Dict, Iterable, List, NamedTuple, Optional, Tuple

from lib.checkout_identity import owning_checkout_root, same_repo
from lib.git_command_parse import (
    _STATEMENT_SEPARATORS,
    _tokenize_command,
    GitInvocation,
    expand_subcommand_aliases,
    find_git_invocations,
    normalize_msys_path,
)
from lib.git_utils import run_git_command
from lib.shell_literal_env import expand_known, literal_assignments

_logger = logging.getLogger("command_target")

_GIT_DIR_OVERRIDES = frozenset({"GIT_DIR", "GIT_WORK_TREE", "--git-dir", "--work-tree"})


class GitTargets(NamedTuple):
    """roots：同 repo 的目標 checkout 根（去重，依出現順序）。
    undecided：有呼叫判不出目標；此時 roots 含 host_root。"""

    roots: List[str]
    undecided: bool


def invocation_checkout(inv: GitInvocation) -> Optional[str]:
    """單一呼叫作用的 checkout 根；目錄不明、以 GIT_DIR 類覆寫、不存在或不在 repo 內時回 None。"""
    if is_undecided(inv) or not inv.effective_dir or not os.path.isdir(inv.effective_dir):
        return None
    root = owning_checkout_root(os.path.join(os.path.realpath(inv.effective_dir), "."))
    return None if root is None else os.path.realpath(root)


def is_undecided(inv: GitInvocation) -> bool:
    """目錄含變數、折返等，或以 GIT_DIR、--git-dir 類改寫目標。"""
    return inv.dir_unknown or any(
        token.partition("=")[0] in _GIT_DIR_OVERRIDES
        for token in inv.statement[:inv.subcommand_index])


def _cd_may_have_failed(inv: GitInvocation) -> bool:
    """目錄來自 cd 而非 -C，且該目錄不存在。

    `cd <不存在>; git commit` 的 cd 失敗後 git 仍在原目錄執行；-C 指向不存在的
    目錄則 git 本身失敗。
    """
    directory = inv.effective_dir
    return bool(directory) and not inv.dash_c_paths and not os.path.isdir(directory)


_QUOTED = re.compile(r"""'[^']*'|"[^"]*\"""")
_SIMPLE_GIT_SUBCOMMANDS = frozenset({"add", "commit", "diff", "status"})
# cd 目標的原文：引號外只收不會被 shell 改寫的字元（\w 含非 ASCII 文字）
_CD_WITH_LITERAL_TARGET = re.compile(
    r"""cd[ \t]+(?:'[^']*'|"[^"]*"|[\w./+,-])+[ \t]*(?=&&|\Z)""")


def leaves_host_checkout(command: str, host_root: str) -> bool:
    """能證明整條命令的 git 都不在 host_root 執行。

    只認一種形式：第一句是 cd 到存在的絕對路徑，其餘每句都是不帶全域選項的 git 命令，
    語句間全程以 && 相接，且 git 回報目標是另一個獨立 checkout。
    出現展開、跳脫、群組、管線、重導向、背景、註解、CR，或引號外的分號與換行時
    一律回 False。
    """
    if "\r" in command or re.search(r"[$`\\]", command):
        return False
    command = command.strip(" \t\n")
    bare = _QUOTED.sub("Q", command)
    if re.search(r"""['"<>|(){}#;\n]""", bare) or "&" in bare.replace("&&", ""):
        return False
    if not _CD_WITH_LITERAL_TARGET.match(command):
        return False
    words = [w for w in (shlex.split(part) for part in _split_simple(command)) if w]
    if not words or len(words[0]) != 2 or words[0][0] != "cd":
        return False
    directory = words[0][1]
    if not directory.startswith("/") or ".." in directory.split("/") or not os.path.isdir(directory):
        return False
    if any(w[0] != "git" or len(w) < 2 or w[1] not in _SIMPLE_GIT_SUBCOMMANDS for w in words[1:]):
        return False
    return _is_separate_checkout(directory, host_root)


def _is_separate_checkout(directory: str, host_root: str) -> bool:
    """git 認定 directory 與 host_root 的工作目錄、git 目錄皆不同；查詢失敗回 False。"""
    identities = []
    for path in (directory, host_root):
        ok, output = run_git_command(
            ["rev-parse", "--show-toplevel", "--absolute-git-dir"], cwd=path)
        lines = output.split("\n") if ok else []
        if len(lines) != 2:
            return False
        identities.append(lines)
    try:
        # samefile 涵蓋 realpath 相同，另認得大小寫不同的同一路徑
        return not any(map(os.path.samefile, *identities))
    except OSError:
        return False


def _split_simple(command: str) -> List[str]:
    """以引號外的 && 切開；只供已排除跳脫、展開、分號與換行的命令使用。"""
    parts, start = [], 0
    for m in re.finditer(r"""'[^']*'|"[^"]*"|&&""", command):
        if m.group()[0] not in "'\"":
            parts.append(command[start:m.start()])
            start = m.end()
    return parts + [command[start:]]


def resolve_git_targets(
    command: str, payload: dict, host_root: str, subcommands: Iterable[str],
    host_expected: bool = False,
) -> GitTargets:
    """command 中指定子命令作用的同 repo checkout。

    起點為 payload 的 cwd，缺少時為 host_root。命令無法切分或任一呼叫判不出目標時，
    補上 host_root 並標記 undecided；其他 repo 與 -C 指向的不存在目錄不列入。
    host_expected 為呼叫端既有判定認為該檢查 host_root；此時除非
    leaves_host_checkout 能證明離開，roots 一律含 host_root。host_root 排在最前。
    沒有符合的呼叫且未保留 host_root 時 roots 為空且 undecided 為 False。
    """
    cwd = payload.get("cwd")
    base = cwd if isinstance(cwd, str) and cwd else str(host_root)
    host = os.path.realpath(str(host_root))
    invocations = find_git_invocations(command, subcommands, base_dir=base, scan=True)
    if invocations is None:
        return GitTargets([host], True)
    undecided = False
    keep_host = host_expected and not leaves_host_checkout(command, host)
    roots: List[str] = [host] if keep_host else []
    for inv in invocations:
        if is_undecided(inv) or _cd_may_have_failed(inv):
            undecided = True
            roots.append(host)
            continue
        directory = inv.effective_dir
        # host_root 由呼叫端認定，不要求其下有 .git
        at_host = bool(directory) and os.path.isdir(directory) and os.path.realpath(directory) == host
        try:
            root = host if at_host else invocation_checkout(inv)
            listed = root is not None and (root == host or same_repo(root, host))
        except ValueError:  # .git 檔內容無法解碼
            undecided, root, listed = True, host, True
        if listed:
            roots.append(root)
    if host in roots:  # 多目標共用總預算，先驗證 session checkout
        roots.insert(0, host)
    return GitTargets(list(dict.fromkeys(roots)), undecided)


def place_in_own_repo(
    command: str, invocations: List[GitInvocation], base_dir: str, host_root: str
) -> List[GitInvocation]:
    """看不出目錄的呼叫，代入同命令的字面賦值後落在 host_root 同一個 repo 時，換成該目錄；其餘原樣。

    不是證明：賦值可能沒有執行，因此不認其他 repo，呼叫端不可據此放行它們。
    """
    if not any(inv.dir_unknown for inv in invocations):
        return invocations
    kinds = {inv.via_scan for inv in invocations}
    found = find_git_invocations(
        _with_literals(command), {inv.subcommand for inv in invocations}, base_dir=base_dir, scan=True)
    found = [inv for inv in found or [] if inv.via_scan in kinds]
    if len(found) != len(invocations):
        return invocations
    return [
        replace(old, effective_dir=new.effective_dir, dir_unknown=False)
        if old.dir_unknown and _is_in_repo_of(new, host_root) else old
        for old, new in zip(invocations, found)
    ]


def _is_in_repo_of(inv: GitInvocation, host_root: str) -> bool:
    try:
        root = invocation_checkout(inv)
        return root is not None and (root == os.path.realpath(host_root) or same_repo(root, host_root))
    except ValueError as exc:  # .git 檔內容無法解碼
        _logger.warning("command_target: checkout undecodable, treated as unknown: %s", exc)  # i18n-exempt
        return False


def _with_literals(command: str) -> str:
    """把 cd 與 -C 後面的字代入字面賦值，並把 `cd <目錄> || exit` 改成 `cd <目錄>`：cd 失敗時其後不會執行。

    `bash -c` 的腳本不代入：內層看不到未匯出的變數。
    """
    words: List[str] = []
    position = 0  # 目前語句的序號，算法與 literal_assignments 的 before 相同
    in_statement = skipping = False
    for token in _tokenize_command(command) or []:
        if token in _STATEMENT_SEPARATORS:
            words.append(token)
            position += in_statement
            in_statement = skipping = False
            continue
        in_statement = True
        if token == "exit" and words[-1:] == ["||"] and words[-3:-2] == ["cd"]:
            words.pop()
            skipping = True  # 連同 exit 的結束碼略過
        elif not skipping:
            if "$" in token and words[-1:] in (["cd"], ["-C"]):
                token = expand_known(token, literal_assignments(command, before=position, must_run=True)) or token
            words.append(shlex.quote(token))
    return " ".join(words)


UNDECIDED_TARGET_NOTE = (
    "判不出命令的目標目錄（含變數、折返，或命令無法切分），本次依 session 所在 checkout 檢查，"
    "目標 checkout 未經驗證。請改用字面絕對路徑（git -C <abs>）。"
)


def checked_checkout_note(root: str, undecided: bool = False) -> str:
    """訊息附註：檢查的是哪個 checkout；判不出目標時寫明退回 session 所在 checkout。"""
    note = f"被檢查的 checkout：{root}"
    return f"{note}\n{UNDECIDED_TARGET_NOTE}" if undecided else note


# ===== 目標目錄的證明 =====
#
# 只回答「能不能證明這個操作作用在哪個目錄」，不負責找出命令裡有沒有這個操作：守衛沿用
# 原本的偵測，拿證明來放行誤擋或補上漏擋。文法全部是正面清單，不認得的寫法一律沒有證明；
# 不要為了多證明幾種寫法而放寬，判錯的代價是漏擋。

_NAME = r"[A-Za-z_]\w*"
_DOUBLE = r'"(?:[^"\\`$]|\$\{%s\}|\$%s|\$[?#$])*"' % (_NAME, _NAME)
_SINGLE = r"'[^']*'"
_BARE = r"(?:[\w./:@%%+,=^~*?\[\]-]|\$\{%s\}|\$%s|\$[?#$])+" % (_NAME, _NAME)
_END = r"(?=[ \t\n;&|]|\Z)"
_TOKEN = re.compile(
    r"(?P<space>[ \t]+)"
    r"|(?P<separator>&&(?!&)|;(?!;)|\n|\|(?![|&]))"
    r"|(?P<redirect>(?:2>&1|(?:[12]|&)?>{1,2}[ \t]*/dev/null)%s)"
    r"|(?P<assign>%s=(?:%s|%s)%s)"
    r"|(?P<double>%s%s)|(?P<single>%s%s)|(?P<bare>%s%s)"
    % (_END, _NAME, _DOUBLE, _SINGLE, _END, _DOUBLE, _END, _SINGLE, _END, _BARE, _END))
_MESSAGE = re.compile(r""""\$\(cat <<'(\w+)'\n""")
_REFERENCE = re.compile(r"\$(?:\{(%s)\}|(%s)|[?#$])" % (_NAME, _NAME))
_COMMENT = re.compile(r"[ \t]*#[^\n]*")
_WORD_END = re.compile(_END)
_ZSH_MODIFIER = re.compile(r"[:\[]")  # zsh 的 $W:h 與 $W[1] 會改變值
_PRINTABLE = re.compile(r"[^\x00-\x08\x0b-\x1f\x7f]*")

_FILTERS = frozenset({"head", "tail", "grep", "cat", "wc", "sort", "uniq", "cut", "tr", "nl"})
_READ_ONLY = _FILTERS | {
    "echo", "printf", "ls", "test", "[", "true", "pwd", "date", "stat", "file", "diff", "cmp",
    "basename", "dirname", "realpath", "readlink",
}
_OTHER_COMMANDS = frozenset({"mkdir"})  # 不改變既有目錄，但不算唯讀
_MESSAGE_FLAGS = frozenset({"-m", "-qm", "-am", "--message"})
_GIT_FLAGS = frozenset({"--no-pager", "--no-optional-locks"})
_GIT_CONFIG = re.compile(r"(?:user\.name|user\.email|commit\.gpgsign|core\.hooksPath|core\.quotepath)=")
# 不改變目錄屬於哪個 repo 的子命令；不在清單的可能是別名（內容任意）或會改變 repo 的位置
_GIT_COMMANDS = frozenset({
    "add", "stage", "blame", "branch", "cat-file", "check-ignore", "checkout", "cherry-pick", "clean", "commit",
    "describe", "diff", "diff-tree", "fetch", "for-each-ref", "grep", "log", "ls-files", "ls-remote", "ls-tree",
    "merge", "merge-base", "pull", "push", "rebase", "reflog", "reset", "restore", "rev-list", "rev-parse",
    "revert", "shortlog", "show", "show-ref", "stash", "status", "switch", "tag",
})
# 會改寫工作目錄的子命令：之後只有同一個 repo 頂層可信，其他路徑可能已換成別的 repo
_REWRITES_TREE = frozenset({
    "checkout", "cherry-pick", "clean", "merge", "pull", "rebase", "reset", "restore", "revert", "stash", "switch",
})
_REBASE_EXEC = re.compile(r"-[^-]*x|--ex")  # rebase -x、-ix、--exec 及其縮寫：引數是任意命令
# 會影響命令查找、目錄或 git 目標的變數，或由 shell 自行改寫的變數；zsh 的小寫同義變數一併列入
_SPECIAL_NAMES = re.compile(
    r"(?:GIT_|LD_|DYLD_|BASH|ZSH|ZDOT)\w*|IFS|ENV|HOME|PATH|CDPATH|PWD|OLDPWD|SHELLOPTS|TMPDIR"
    r"|_|DIRSTACK|path|cdpath|fpath|argv|status|options|aliases|functions|commands|dirstack")
_GIT_ENVIRONMENT = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS")

UNPROVEN = "unproven"

_TEMP_ROOTS = ("/tmp", "/var/tmp")
_TEMP_PARENTS = ("/var/folders", *_TEMP_ROOTS)  # TMPDIR 可被設成任何目錄，只採用位於這些目錄之下的
ENV_TEST_TEMP_ROOT = "HOOK_TEST_TEMP_ROOT"  # 測試用：取代暫存區清單（測試的 repo 都建在暫存區內）


# 不要求前面有 git：`$G push`、`git -C "$(a | b)" push`、`push_all.sh` 都要算；提到 push 的文字會多擋，
# 方向安全。看不到的：git 別名與名稱不含這些字的自訂腳本
_PUSH_WORDS = re.compile(r"(?<![A-Za-z])push(?![A-Za-z])|version[-_]release")


def mentions_push(command: str) -> bool:
    """命令文字是否出現推送字樣。看不出 git 操作的目標時，據此決定擋下或只提醒。"""
    return bool(_PUSH_WORDS.search(command))


class CommandTarget(NamedTuple):
    """一次操作。words：已代入變數的字，看不出值的為 None。
    directory：證明得出時為實際目錄（realpath），證明不出為 None。
    unknown：證明不出時為 UNPROVEN，證明得出為空字串。"""

    words: List[Optional[str]]
    directory: Optional[str]
    unknown: str


class RepoState(NamedTuple):
    """disposable：系統暫存區內的獨立 repo。dirty：有未提交或未追蹤內容，查不到時為 True。"""

    disposable: bool
    dirty: bool


def git_targets(command: str, subcommands: Iterable[str], base_dir: str) -> Optional[List[CommandTarget]]:
    """命令中每一次指定子命令的 git 呼叫，依出現順序；整條命令有不認得的寫法回 None。

    words 從子命令開始，不含 git 與全域選項。
    """
    wanted = expand_subcommand_aliases(subcommands)
    return _prove(command, base_dir, lambda words: False, wanted)


def command_targets(command: str, heads: Iterable[str], base_dir: str) -> Optional[List[CommandTarget]]:
    """命令中每一次以 heads 開頭的陳述（ticket、gh 等不改變目錄的命令），其餘同上。"""
    wanted = frozenset(heads)
    return _prove(command, base_dir, lambda words: words[0] in wanted, None)


def proven_git_dirs(command: str, subcommands: Iterable[str], base_dir: str) -> Optional[List[str]]:
    """每一次指定的 git 呼叫都證明得出目錄時回目錄清單，否則 None。沒有呼叫也回 None。"""
    calls = git_targets(command, subcommands, base_dir)
    if not calls or any(call.directory is None for call in calls):
        return None
    return [call.directory for call in calls]


def repo_state(directory: str, host_root: str) -> RepoState:
    """directory 所在的 repo 是否可拋棄。主 repo 的 linked worktree 放在暫存區也不算。

    主 repo 本身在暫存區時，分不出暫存區內的 repo 是否屬於它，一律不可拋棄。
    """
    ok, out = run_git_command(["rev-parse", "--show-toplevel", "--git-common-dir"], cwd=directory)
    lines = out.splitlines() if ok else []
    if len(lines) != 2:
        return RepoState(False, True)
    top, common = (os.path.realpath(os.path.join(directory, line)) for line in lines)
    ok, host = run_git_command(["rev-parse", "--git-common-dir"], cwd=host_root)
    if not ok or _in_temp_area(os.path.realpath(os.path.join(host_root, host.strip()))):
        return RepoState(False, True)
    # git-new-workdir 式的目錄以 symlink 共用別的 repo 的 refs 與 objects，提交會寫進那個 repo
    stores = [os.path.realpath(os.path.join(common, name)) for name in ("refs", "objects")]
    if not all(_in_temp_area(path) for path in (top, common, *stores)):
        return RepoState(False, True)
    ok, status = run_git_command(["status", "--porcelain", "--untracked-files=normal"], cwd=directory)
    return RepoState(True, not ok or bool(status.strip()))


def _in_temp_area(path: str) -> bool:
    test_root = os.environ.get(ENV_TEST_TEMP_ROOT)
    if test_root:
        return _is_under(path, [test_root])
    system = os.path.realpath(tempfile.gettempdir())
    return _is_under(path, [*_TEMP_ROOTS, system] if _is_under(system, _TEMP_PARENTS) else _TEMP_ROOTS)


def _is_under(path: str, roots: Iterable[str]) -> bool:
    return any(path.startswith(os.path.realpath(root).rstrip(os.sep) + os.sep) for root in roots)


def _target(words: List[Optional[str]], directory: Optional[str]) -> CommandTarget:
    return CommandTarget(words, directory, "" if directory else UNPROVEN)


class _Unproven(Exception):
    """命令含不認得的寫法。"""


class _Word(NamedTuple):
    text: str       # 去引號，變數未代入
    expands: bool   # 會做變數代入（單引號內不會）
    quoted: bool
    name: str = ""  # NAME=值 的 NAME；此時 text 為值


def _prove(command: str, base_dir: str, selects, subcommands) -> Optional[List[CommandTarget]]:
    try:
        if any(os.environ.get(name) for name in _GIT_ENVIRONMENT):
            return None
        return _Prover(base_dir, selects, subcommands).run(_parse(command))
    except _Unproven:
        return None
    except Exception as exc:  # 證明不出只是少放行一次；例外不可外溢成守衛失效
        _logger.warning("command_target: proof failed, treated as unproven: %r", exc)  # i18n-exempt
        return None


def _parse(command: str) -> List[List[List[List[_Word]]]]:
    """命令 → 以分號或換行分開的串 → 以 && 相接的管線 → 以 | 相接的陳述 → 字。"""
    if not _PRINTABLE.fullmatch(command):
        raise _Unproven("character")
    chains: List[List[List[List[_Word]]]] = [[[[]]]]
    position = 0
    joined = True  # 前一個符號是 && 或 |，或在命令開頭：換行是續行
    while position < len(command):
        statement = chains[-1][-1][-1]
        line_start = position == 0 or command[position - 1] == "\n"
        comment = _COMMENT.match(command, position) if line_start and not statement else None
        if comment:
            position = comment.end()
            continue
        word, end = _message(command, position, statement)
        if word is None:
            match = _TOKEN.match(command, position)
            if match is None:
                raise _Unproven("token")
            end, kind = match.end(), match.lastgroup
            if kind == "separator":
                joined = _separate(chains, match[0], joined)
                position = end
                continue
            word = None if kind in ("space", "redirect") else _word(match[0], kind)
            if kind == "redirect" and not statement:
                raise _Unproven("redirect without command")
        if word is not None:
            statement.append(word)
            joined = False
        position = end
    if not chains[-1][-1][-1]:
        if len(chains[-1]) > 1 or len(chains[-1][-1]) > 1:
            raise _Unproven("dangling operator")
        chains.pop()
    return chains


def _separate(chains, symbol: str, joined: bool) -> bool:
    """處理一個分隔符，回傳其後的換行是否為續行。"""
    if not chains[-1][-1][-1]:
        if symbol == "\n" and joined:
            return True
        raise _Unproven("empty statement")
    if symbol == "|":
        chains[-1][-1].append([])
    elif symbol == "&&":
        chains[-1].append([[]])
    else:
        chains.append([[[]]])
    return True


def _word(raw: str, kind: str) -> _Word:
    name = ""
    if kind == "assign":
        name, raw = raw.split("=", 1)
    elif kind == "bare" and (match := re.match(r"(%s)=(.*)" % _NAME, raw)):
        name, raw = match[1], match[2]
    quoted = raw[:1] in ("'", '"')
    return _Word(raw[1:-1] if quoted else raw, raw[:1] != "'", quoted, name)


def _message(command: str, position: int, statement: List[_Word]) -> Tuple[Optional[_Word], int]:
    """git commit -m 之後的 "$(cat <<'EOF' … EOF 換行 )"；唯一認得的命令替換。"""
    match = _MESSAGE.match(command, position)
    if match is None:
        return None, position
    texts = [w.text for w in statement]
    if texts[:1] != ["git"] or "commit" not in texts or texts[-1] not in _MESSAGE_FLAGS:
        raise _Unproven("substitution")
    start = match.end()
    while start < len(command):
        end = command.find("\n", start)
        line = command[start:] if end < 0 else command[start:end]
        if line == match[1]:
            body = command[match.end():start]
            # bash 3.2 掃描 $( ) 時不認得 heredoc，正文的引號與不成對的括號會改變切分
            plain = not re.search(r"""['"\\`]""", body) and body.count("(") == body.count(")")
            if plain and command.startswith(')"', end + 1) and _WORD_END.match(command, end + 3):
                return _Word("message", False, True), end + 3
            break
        if end < 0:
            break
        start = end + 1
    raise _Unproven("heredoc")


class _Prover:
    def __init__(self, base_dir: str, selects, subcommands):
        self.base_dir, self.selects, self.subcommands = base_dir, selects, subcommands
        self.moved = False  # 已執行過會改變 repo 位置的子命令，之後的目錄都不可信
        self.rewritten: Optional[str] = None  # 已被改寫工作目錄的那個目錄；空字串代表看不出是哪個
        self.values: Dict[str, Tuple[Optional[str], int]] = {}  # 名稱 → (值, 只在哪個串內有效；-1 為之後都有效)

    def run(self, chains) -> List[CommandTarget]:
        statements = [s for chain in chains for pipeline in chain for s in pipeline]
        names = [w.name for s in statements for w in s if self._is_assignment(s)]
        if len(names) != len(set(names)) or any(_SPECIAL_NAMES.fullmatch(n) for n in names):
            raise _Unproven("assignment")
        only_reads = all(self._is_assignment(s) or self._reads(s) for s in statements)
        place = self._directory(self.base_dir) if only_reads else None
        found: List[CommandTarget] = []
        for number, chain in enumerate(chains):
            changed = False
            for step, pipeline in enumerate(chain):
                self._check_pipeline(pipeline)
                for statement in pipeline:
                    if self._is_assignment(statement):
                        for word in statement:
                            self.values[word.name] = (self._value(word, number), -1 if step == 0 else number)
                        continue
                    if statement[0].text == "cd":
                        place, changed = self._after_cd(statement, number), True
                        continue
                    found.extend(self._call(statement, number, place))
            if changed:
                place = None  # 離開這一串後，看不出 cd 有沒有執行
        return found

    @staticmethod
    def _is_assignment(statement: List[_Word]) -> bool:
        return all(word.name for word in statement)

    def _reads(self, statement: List[_Word]) -> bool:
        words = [w.text for w in statement]
        return words[0] in _READ_ONLY or words[0] == "git" or self.selects(words)

    def _check_pipeline(self, pipeline) -> None:
        for order, statement in enumerate(pipeline):
            first = statement[0]
            alone = len(pipeline) == 1
            if self._is_assignment(statement) or (first.text == "cd" and not first.quoted):
                if not alone:
                    raise _Unproven("cd or assignment in pipeline")
                continue
            if first.quoted or first.name or first.text not in _READ_ONLY | _OTHER_COMMANDS | {"git"} and not self.selects([first.text]):
                raise _Unproven("command")
            if order and first.text not in _FILTERS or not alone and first.text in _OTHER_COMMANDS:
                raise _Unproven("pipeline")
            if first.text == "printf" and any(w.text.startswith("-") or w.expands and "$" in w.text for w in statement[1:2]):
                raise _Unproven("printf option")  # -v 會改寫變數

    def _after_cd(self, statement: List[_Word], number: int) -> Optional[str]:
        return self._directory(self._value(statement[1], number)) if len(statement) == 2 else None

    def _trusted(self, place: Optional[str]) -> Optional[str]:
        """前面的 git 子命令執行後仍可信的目錄，否則 None。"""
        return None if self.moved or self.rewritten not in (None, place) else place

    def _call(self, statement: List[_Word], number: int, place: Optional[str]) -> List[CommandTarget]:
        words = [self._argument(word, number) for word in statement]
        if statement[0].text != "git":
            return [_target(words, self._trusted(place))] if self.selects(words) else []
        index = 1
        while index < len(statement) and (words[index] is None or words[index].startswith("-")):
            option = words[index]
            if option == "-C" and index == 1:
                place = self._directory(words[2]) if len(words) > 2 else None
                index += 2
            elif option == "-c" and index + 1 < len(words) and _GIT_CONFIG.match(statement[index + 1].text):
                index += 2
            elif option in _GIT_FLAGS:
                index += 1
            else:
                raise _Unproven("git option")
        subcommand = words[index] if index < len(words) else None
        asked = self.subcommands is not None and subcommand in self.subcommands
        if subcommand not in _GIT_COMMANDS and not asked:
            raise _Unproven("git subcommand")
        if subcommand == "rebase" and any(w is None or _REBASE_EXEC.match(w) for w in words[index + 1:]):
            raise _Unproven("rebase exec")
        place = self._trusted(place)
        found = [_target(words[index:], place)] if asked else []
        if subcommand in _REWRITES_TREE:
            # 子目錄可能被換成 symlink；只有 repo 頂層不會被自己的子命令換掉
            self.rewritten = place if place and os.path.lexists(os.path.join(place, ".git")) else ""
        self.moved = self.moved or subcommand not in _GIT_COMMANDS
        return found

    def _argument(self, word: _Word, number: int) -> Optional[str]:
        value = self._value(word, number)
        return f"{word.name}={value}" if word.name and value is not None else value

    def _value(self, word: _Word, number: int) -> Optional[str]:
        """字的值；含看不出值的變數、萬用字元或開頭的 ~ 時為 None。"""
        if not word.quoted and (re.search(r"[*?\[]", word.text) or word.text.startswith("~")):
            return None
        pieces: List[str] = []
        end = 0
        for match in _REFERENCE.finditer(word.text) if word.expands else ():
            value, scope = self.values.get(match[1] or match[2] or "", (None, -1))
            if value is None or scope not in (-1, number):
                return None
            if not word.quoted and (not value or re.search(r"[\s*?\[]", value)):
                return None  # 未加引號時會再分詞，空值整個消失
            if match[2] and _ZSH_MODIFIER.match(word.text, match.end()):
                return None
            pieces += [word.text[end:match.start()], value]
            end = match.end()
        return "".join(pieces) + word.text[end:]

    def _directory(self, path: Optional[str]) -> Optional[str]:
        """字面絕對路徑且現在可進入時回實際目錄；含 `..` 時 cd 與 -C 的解讀可能不同，不採用。"""
        path = normalize_msys_path(path) if path else ""
        if not os.path.isabs(path) or ".." in path.split("/") or not os.path.isdir(path) or not os.access(path, os.X_OK):
            return None
        parent = os.path.realpath(os.path.dirname(path.rstrip("/")))
        if self.rewritten and _is_under(parent + os.sep, [self.rewritten]):
            return None  # 路徑穿過已被改寫的目錄，現在的解析結果不可信
        return os.path.realpath(path)

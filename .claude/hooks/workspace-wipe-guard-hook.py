#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml"]
# ///
"""
Workspace Wipe Guard Hook - PreToolUse Hook

功能: 偵測全工作區破壞性 git 操作（stash 建立 / checkout 丟棄整個工作區 /
      reset --hard / clean -f / restore 丟棄整個工作區），符合下列任一
      條件即 DENY 阻擋（exit 2，stderr 訊息，含安全替代方案）：
        (a) 並行派發中（dispatch-active.json 有活躍記錄）
        (b) 主 repo 有未提交的 tracked 變更（無論是否並行）
      兩者皆否（非並行期且主 repo 乾淨）僅 WARN 提醒（exit 0）。

Hook Event: PreToolUse
Matcher: Bash
Decision: DENY（exit 2，stderr 訊息）| WARN（exit 0，stderr 訊息）| allow（無輸出）

============================================================
背景（2026-08 某次多代理人並行派發 wave 期間近失事件）
============================================================
某次並行派發 wave 執行期間，一個實作代理人為量測修復前後的測試通過數
基線而執行 `git stash`。該操作清空整個工作區，含當時另外兩個並行代理人
尚未 commit 的變更。本次 stash pop 完整還原、零遺失，屬近失事件而非
事故——但成立與否取決於時序運氣：若 pop 之前任一代理人寫入檔案，或 pop
失敗、或 session 中斷，未 commit 工作即遺失且無 reflog 可救。

同一 wave 內第二次：另一個實作代理人也用 `git stash` 做失敗歸屬鑑別
（確認多筆失敗與自身變更無關）。兩次用途不同（基線對照 / 歸因鑑別），
但都源於同一動機——並行環境下想隔離觀測。這代表 stash 不是個別代理人的
習慣，是並行環境的自然反射：**攔截而不給替代只會讓下一個人找別的危險
方法**，故本守衛的 DENY 訊息必須列出安全替代（git worktree、單檔 diff
對照），不能只攔截不給路。

既有 bare-commit-guard-hook.py 已依 dispatch-active.json 攔截並行期無
pathspec 的裸 git commit，但涵蓋範圍限於 commit。裸 commit 只是把他人
staged 檔案一併提交（內容仍在版本裡，可 revert）；本守衛涵蓋的五種操作
是把「未 commit 的內容」從工作區移除或覆寫，無版本可還原——嚴重度更高，
守衛涵蓋卻是空白（守衛擋住了較輕的、放行了較重的）。

============================================================
背景（2026-08：DENY 條件擴充，PC-019 事故鏈第四步覆蓋缺口）
============================================================
PC-019 的資料丟失發生於實作代理人「完成之後」——此時 dispatch-active.json
已清空，若 DENY 條件仍綁定「是否有派發活躍」，守衛在事故實際發生的時點
（PM 執行 stash + checkout + stash drop）恰好降級為 WARN 放行，防護在
最需要的時刻失效。本守衛防的資產是「主 repo 未提交的內容」，不是「派發
是否進行中」——兩者在事故當下不同步，故 DENY 條件由「僅綁派發活躍狀態」
擴充為「並行期 OR 主 repo 有未提交 tracked 變更」，兩條件為 OR 關係，任一
成立即 DENY。「tracked」限定：僅 tracked 檔案的未提交變更（modified /
staged 等）計入，未追蹤新檔案（`??`）不計入——後者本就不受 git 版本控制
保障，風險模型與本守衛聚焦的「無版本可還原」場景不同。

============================================================
涵蓋範圍
============================================================
1. git stash（建立形式：裸 stash / push / save，含 -u｜--include-untracked；
   排除 pop / apply / list / show / drop / clear / branch / create 等不清空工作區
   的子命令）
2. git checkout 丟棄整個工作區：`git checkout -- .`、`git checkout .`，
   含帶 ref 前綴形式（如 `git checkout HEAD -- .`、`git checkout main -- .`），
   `./`、`:/` 同義；另含 `git checkout -f`、`git switch -f`／`--discard-changes`
3. git reset --hard、--merge（不支援 pathspec，任一形式一律視為破壞全工作區）
4. git clean -f（含 -fd 等任意 force 旗標組合，不要求同時有 -d——單獨
   -f 已足以刪除未追蹤檔案，仍屬全工作區破壞性操作）
5. git restore 丟棄整個工作區：`git restore .`（預設即動 working tree）、
   含明示 `--worktree`／`--source=<ref>` 者。**例外**：`git restore
   --staged .`（僅 `--staged`，未同時帶 `--worktree`）只動 index、不動
   working tree——與其餘四種操作的風險模型不同（unstage 是可逆操作，
   `git add` 即可復原，不會遺失任何檔案內容），故不列入偵測範圍。
6. git submodule foreach 執行上列任一操作

重導向（`2>&1`、`> 檔`、`&>/dev/null` 等）不是引數：帶與不帶都判一次，任一成立即算；
寫在 git 與子命令之間的先拿掉再判。

豁免：帶 `--` pathspec 的 stash / clean 形式（判準與 bare-commit-guard-hook
的 `_PATHSPEC_RE` 一致：`--` 前後皆為空白或字串邊界）；checkout / restore
僅在目標為獨立的 `.`、`./`、`:/`（整個工作區）時觸發，指定特定檔案的形式（如
`git checkout -- src/foo.py`、`git restore -- src/foo.py`）從不匹配偵測
規則，不需額外豁免判斷。

============================================================
範疇邊界（刻意不做，非遺漏）
============================================================
- `git restore --staged .`（純 index 操作）刻意排除，理由見上「涵蓋範圍」
  第 5 項的風險模型說明。
- dispatch 狀態與主 repo 未提交狀態一律讀取專案根目錄（get_project_root()，
  經 CLAUDE_PROJECT_DIR 恆指主 repo，不隨 worktree 內執行時的實際 cwd 改變）。

目標 repo 解析（2026-09 修正 scratch repo 誤擋）：守衛的隱含前提是「git
命令的目標必為主 repo」，在 scratch repo 做 git 實驗（`git -C <他 repo>
stash`、`(cd <他 repo> && git stash create)`）時前提不成立，主 repo 的髒污／
派發狀態與該命令無關卻被擋。故判定前先解析目標：`-C <dir>` 或先前語句的
`cd <dir>` → `git -C <dir> rev-parse --show-toplevel` 與專案根比對，目標不是
主 repo（toplevel 與 git common dir 皆不同）時放行並寫日誌，那個 repo 有未提交或
未追蹤內容時另附提醒。

取捨（fail-closed，維持保守原意）：任何無法確認的情形一律視為主 repo 並照舊
判定——`-C` 含 `$VAR`／命令替換／`~`、目錄不存在、git 執行失敗、cwd 隱含
形式（無 -C 亦無 cd）、-C 與 cd 併用、同命令任一呼叫目標為主 repo。寧可誤擋
scratch repo 上的命令，也不因解析錯誤放行對主工作區的破壞性操作。
`_get_active_dispatch_count` 的全量計數語意不在本次變更範圍。

linked worktree（2026-11 放寬）：目標是主 repo 的 linked worktree（toplevel 不同、
git common dir 相同）時，原本一律視為主 repo，清理無人使用的半刪 worktree 也會因
別處的活躍派發而被擋。現改為看派發條目是否綁在該 worktree：沒有任何條目的
work_checkout 指向該根、也沒有 work_checkout 不明的條目，而且該 worktree 的
`git status --porcelain` 只有 tracked 檔的刪除（或沒有變更）時放行，不套用主 repo
的並行期與未提交條件。後一條件的理由：各線 session 直接在自己的 worktree 工作、
不經派發條目，沒有派發綁定不代表沒人在用；只有刪除時清空操作只會還原或暫存已刪除
的檔案。有綁定、位置不明、派發記錄讀不到、有刪除以外的變更、status 讀取失敗、
或 `git clean` 帶 -x／-X（會刪 ignored 檔，status 不列）時，維持主 repo 判定。
計入全部條目，不排除孤兒。

目標判不出時一律擋（2026-12）：目錄含變數或萬用字元、前面的 cd 不一定執行、以 GIT_DIR、
--git-dir、--work-tree、core.worktree 或 env -C 改寫目標，以及含清空類子命令字樣而
無法切分的命令。過去改查 session 所在 checkout，它乾淨時就放行，實際被清空的是另一
個有未提交內容的 checkout。目錄現在不存在時 git 會失敗，仍查 session 所在 checkout。

============================================================
背景（2026-09：偵測改為命令位置 token 比對，修復引號內參數誤判）
============================================================
先前版本以正規表示式對「整段命令字串原文」做 search（僅先剝離 heredoc 本
體），偵測目標是「要執行的命令」，掃描範圍卻是「命令字串全文含引號內的
參數」——`ticket create --why "...以 git stash 暫存..."` 這類命令，`--why`
的描述文字只是字面提及該操作，並非實際要執行的命令，卻因整段字串包含
`git stash` 子字串而被誤判阻擋。

修復方式：五種偵測器改為呼叫 `find_git_invocations()`（lib.git_command_
parse）取得結構化 git 呼叫，只在「命令位置 token」（shlex tokenize 後，
實際要執行的子命令與其旗標 token）上比對，不再對命令字串原文做全文
regex search。引號內的參數值在 tokenize 階段已收斂為單一 token，與分開的
多個 token 精確比對時不會誤命中。`find_git_invocations` 內部仍先剝離
heredoc 本體，涵蓋範圍與既有行為一致；`ticket create --why` 描述文字含
「git stash」等字樣時，因整段描述是單一 token，不會被拆解出獨立的 `git`
`stash` token，故不再誤判。與 needs-context-listener-hook.py 共用同一條
tokenize pipeline（`parse_command_statements`／`find_git_invocations` 皆
內部呼叫該 pipeline），避免兩支 hook 各自重新實作一份 tokenizer。

============================================================
背景（2026-09：補上 contains_git_word 前置短路，修復不含 git 呼叫的
命令因 shlex 解析失敗而誤報）
============================================================
上一輪修復（見上一節）解決了「引號內文字含 git stash 字樣」的誤判，但
留下另一條路徑：`_invocations_or_conservative_default` 對 tokenize 失敗
（shlex 遇未閉合引號）一律回傳 `parse_failed=True`，呼叫端一律視為「保守
命中」——這個保守預設本身合理（見該函式 docstring），但套用範圍過寬：
即使命令從頭到尾完全不含 `git` 字樣，只要 shlex 解析失敗（如內嵌 python
程式碼引用 ticket md 內文，內文含未跳脫的英文縮寫撇號 `that's`，使命令
字串出現奇數個單引號），仍會被判定「偵測到 git stash」（五種偵測器中
排序最前者）並阻擋，訊息宣稱的操作與命令實際內容無關。

實測重現：`python3 -c 'text = open("t.md").read()\nprint(text.count
("stash"))\n# comment: this ticket'"'"'s about workspace wipe'`
（單引號包裹的 python 程式碼內含英文所有格撇號，使整段命令的單引號數為
奇數）——命令完全不含 `git` 字樣，shlex 卻因引號未閉合拋出
`ValueError: No closing quotation`，`_detect_operation` 判定為
`("git stash", ...)`。

修復方式：`bare-commit-guard-hook.py`／`bash-git-protected-branch-guard-
hook.py`／`commit-stage-guard-gate-hook.py`／`bash-git-add-broad-guard-
hook.py` 皆已在呼叫 `find_git_invocations` 之前先用 `contains_git_word()`
（同一 lib 提供的便宜前置判斷）短路非 git 命令，唯獨本檔案未採用此既有
慣例。本次補上：`_detect_operation()` 於進入五個偵測器之前先檢查
`contains_git_word(command)`，命令完全不含獨立 `git` 字樣時直接回傳
None，不進入任何一種偵測器（也就不會觸發 tokenize 失敗的保守預設）。
真正含 `git` 字樣的命令（無論是否為實際 git 呼叫）行為不變，仍走既有的
tokenize + 保守預設路徑——本修復僅收斂「完全不含 git 字樣」這一個子集，
不改變其餘既有行為邊界。
"""

import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))

from lib import setup_hook_logging, run_hook_safely, read_json_from_stdin, emit_hook_output
from lib.checkout_identity import common_dir
from lib.command_target import checked_checkout_note, invocation_checkout, is_undecided
from lib.dispatch_tracker import (
    filter_dispatches_for_checkout,
    get_state_file_path,
)
from lib.git_command_parse import (
    GitInvocation,
    classify_parse_cause,
    contains_git_word,
    explain_parse_cause,
    find_git_invocations,
    parse_command_statements,
)
from lib.git_utils import (
    FileStatus,
    GitStatusError,
    get_action_root,
    get_project_root,
    get_uncommitted_files_strict,
)


# 建立形式 git stash 的安全子命令（不清空工作區）
_STASH_SAFE_SUBCOMMANDS = frozenset(
    {"pop", "apply", "list", "show", "drop", "clear", "branch", "create"}
)

# force 旗標（--force 或含 f 的單破折號組合，如 -f／-fd／-df）—— clean 用
_FORCE_FLAG_TOKEN_RE = re.compile(r"^(?:--force|-[a-zA-Z]*f[a-zA-Z]*)$")

# --staged／--worktree 旗標（含含大寫 S/W 的單破折號組合）—— restore 用
_STAGED_FLAG_TOKEN_RE = re.compile(r"^(?:--staged|-[a-zA-Z]*S[a-zA-Z]*)$")
_WORKTREE_FLAG_TOKEN_RE = re.compile(r"^(?:--worktree|-[a-zA-Z]*W[a-zA-Z]*)$")
# git clean 會刪 ignored 檔的旗標（-x、-X，可與其他短旗標合寫）
_CLEAN_IGNORED_FLAG_TOKEN_RE = re.compile(r"^-[a-zA-Z]*[xX][a-zA-Z]*$")
# linked worktree 放寬只允許的 status --porcelain 狀態碼：tracked 檔的刪除
_DELETION_ONLY_STATUS = frozenset({" D", "D "})
_STATUS_TIMEOUT_SECONDS = 5
_INDEPENDENT_DIRTY_NOTE = (
    "清空操作的目標是與本專案無關的獨立 repo，已放行；下列目錄有未提交內容，執行後可能無法還原：\n{}"
)
# 代表整個工作區的 pathspec
_WHOLE_TREE_PATHSPECS = frozenset({".", "./", ":/"})
# checkout、switch 的強制旗標；`-bf` 是名為 f 的分支，故 f 之前只收不帶值的短旗標
_FORCE_SWITCH_FLAG_TOKEN_RE = re.compile(r"^(?:--force|--discard-changes|-[dlmqt]*f[a-zA-Z]*)$")
# env 切換目錄的選項；解析端不套用，目標會誤算成目前目錄
_ENV_CHDIR_TOKEN_RE = re.compile(r"^(?:-[a-zA-Z0-9]*C.*|--chdir(?:=.*)?)$")
_EXPORTED_GIT_DIR_RE = re.compile(r"\bexport\s[^;&|\n]*\bGIT_(?:DIR|WORK_TREE|COMMON_DIR)\b")
# 切詞後的重導向符號（其後一個 token 是目標），與切詞時已合併的 2>&1
_REDIRECT_TOKEN_RE = re.compile(r"^(?:&>>?|>>|>\||>&|<>|<&|[<>])$")
_FD_COPY_TOKEN_RE = re.compile(r"^\d+[<>]&\d+$")
# git 與子命令之間的重導向；目標只認不含引號的字，避免破壞外層引號
_REDIRECT_BEFORE_SUBCOMMAND_RE = re.compile(
    r"(\bgit(?:\s+(?:-C|-c)\s+\S+|\s+(?!-[Cc]\s)-[\w-]+(?:=\S*)?)*)"
    r"(?:\s+\d*(?:&>>?|>>|>\||[<>]&|[<>])[ \t]*[\w./$&{}~-]+)+(?=\s)")
# 由 shell 或 xargs、find 展開的字元；展開前的路徑通常不存在，不可當成「目錄不存在」
_EXPANDED_PATH_CHARS = frozenset("*?[{")
_WIPE_WORD_RE = re.compile(r"\b(?:stash|checkout|switch|reset|clean|restore|submodule)\b")


def _invocations_or_conservative_default(command: str, subcommand: str):
    """呼叫 `find_git_invocations`，回傳 `(invocations, parse_failed)`。

    `parse_failed=True` 代表 shlex 無法安全 tokenize（未閉合引號等）；呼叫
    端採保守處理（視為可能命中該操作），理由與本檔其餘讀取失敗處理一致
    （見 `_get_active_dispatch_count` docstring）——tokenize 失敗與「確實
    不含目標操作」是兩種不同狀態，不可混為一談：本守衛防的是不可逆資料
    遺失，寧可對無法判定的命令保守阻擋，也不放行未知風險。
    """
    invocations = find_git_invocations(command, {subcommand}, scan=True)
    if invocations is None:
        return [], True
    if invocations and all(inv.via_scan for inv in invocations):
        # 僅任意位置掃描命中（無位置命中）：辨識不確定，比照無法解析
        return [], True
    # 任意位置掃描命中的呼叫一併交給判定，不因同命令另有一般位置的呼叫就略過
    return invocations, False


def _has_whole_tree_arg_target(args: List[str]) -> bool:
    """判斷子命令引數清單最後一個 token 是否代表整個工作區（`.`、`./`、`:/`）。

    checkout / restore 共用：兩者的破壞範圍判準相同——目標是否為整個工作區
    （見 _WHOLE_TREE_PATHSPECS），只差在旗標語意（restore 另需判斷
    `--staged`/`--worktree`，見 `_is_restore_wipe`）。
    """
    return bool(args) and args[-1] in _WHOLE_TREE_PATHSPECS


def _stash_discards(args: List[str]) -> bool:
    return not (args and args[0] in _STASH_SAFE_SUBCOMMANDS) and "--" not in args


def _limits_paths(args: List[str]) -> bool:
    """`--` 後面還有引數才是指定範圍；結尾的 `--` 不限制任何路徑。"""
    return "--" in args[:-1]


def _forces_switch(args: List[str]) -> bool:
    return not _limits_paths(args) and any(_FORCE_SWITCH_FLAG_TOKEN_RE.match(tok) for tok in args)


def _checkout_discards(args: List[str]) -> bool:
    return _has_whole_tree_arg_target(args) or _forces_switch(args)


def _reset_discards(args: List[str]) -> bool:
    return "--hard" in args or "--merge" in args


def _clean_discards(args: List[str]) -> bool:
    return not _limits_paths(args) and any(_FORCE_FLAG_TOKEN_RE.match(tok) for tok in args)


def _restore_discards(args: List[str]) -> bool:
    """`--staged` 而未同時帶 `--worktree` 時只動 index，不算。"""
    staged_only = any(_STAGED_FLAG_TOKEN_RE.match(tok) for tok in args) and not any(
        _WORKTREE_FLAG_TOKEN_RE.match(tok) for tok in args)
    return _has_whole_tree_arg_target(args) and not staged_only


def _submodule_discards(args: List[str]) -> bool:
    """`git submodule foreach <命令>`：命令本身是清空操作。"""
    script = [tok for tok in args if tok not in ("--recursive", "--quiet", "-q")]
    return script[:1] == ["foreach"] and _detect_operation(" ".join(script[1:])) is not None


_DISCARDS = {
    "stash": _stash_discards,
    "checkout": _checkout_discards,
    "switch": _forces_switch,
    "reset": _reset_discards,
    "clean": _clean_discards,
    "restore": _restore_discards,
    "submodule": _submodule_discards,
}


def _without_redirects(args: List[str]) -> List[str]:
    """去掉重導向符號、它的目標與前面的 fd 數字。

    切詞後分不出引號內的 `>`，所以以 `-` 開頭的下一個字不當成目標，旗標與 `--` 不會被吃掉。
    """
    kept: List[str] = []
    index = 0
    while index < len(args):
        token, following = args[index], args[index + 1:index + 2]
        index += 1
        if _FD_COPY_TOKEN_RE.match(token):
            continue
        if not _REDIRECT_TOKEN_RE.match(token):
            kept.append(token)
            continue
        if kept and kept[-1].isdigit():
            kept.pop()
        if following == ["-"] or following and not following[0].startswith("-"):
            index += 1
    return kept


def _discards(subcommand: str, args: List[str]) -> bool:
    """這次呼叫是否清空工作區；帶與不帶重導向各判一次，任一成立即算，不會因此放寬。"""
    return _DISCARDS[subcommand](args) or _DISCARDS[subcommand](_without_redirects(args))


def _command_discards(command: str, subcommand: str) -> bool:
    invocations, parse_failed = _invocations_or_conservative_default(command, subcommand)
    return parse_failed or any(_discards(subcommand, inv.args) for inv in invocations)


def _is_stash_wipe(command: str) -> bool:
    """偵測建立形式 git stash（清空工作區），排除 pop/apply/list/show/drop/clear/branch/create。"""
    return _command_discards(command, "stash")


def _is_checkout_wipe(command: str) -> bool:
    """偵測 `git checkout -- .`（含帶 ref 前綴、`:/`、`./`）與 `git checkout -f`。"""
    return _command_discards(command, "checkout")


def _is_reset_hard(command: str) -> bool:
    """偵測 `git reset --hard` 與 `--merge`（丟棄已暫存內容）；兩者不支援 pathspec。"""
    return _command_discards(command, "reset")


def _is_clean_force(command: str) -> bool:
    """偵測 `git clean -f`（force 旗標任意組合，含 -fd；不要求同時有 -d）。"""
    return _command_discards(command, "clean")


def _is_restore_wipe(command: str) -> bool:
    """偵測 `git restore .`（含 `./`、`:/`）；只動 index 的 --staged 不算。"""
    return _command_discards(command, "restore")


def _is_switch_wipe(command: str) -> bool:
    """偵測 `git switch -f`／`--discard-changes`。"""
    return _command_discards(command, "switch")


def _is_submodule_wipe(command: str) -> bool:
    """偵測 `git submodule foreach` 執行清空操作。"""
    return _command_discards(command, "submodule")


_WIPE_SUBCOMMANDS = frozenset(_DISCARDS)

# 命令含 git 字樣但無法切詞（未閉合引號等）時的操作名稱：不冠具體子命令
UNPARSEABLE_OPERATION = "無法判定子命令的 git 命令"

# 操作名稱 -> (偵測函式, 安全形式提示｜None 表示無 pathspec 安全形式)
_OPERATIONS = [
    ("git stash", _is_stash_wipe, 'git stash push -- <file>   # 只 stash 指定檔案'),
    ("git checkout -- .", _is_checkout_wipe, 'git checkout -- <file>     # 只還原指定檔案'),
    ("git reset --hard", _is_reset_hard, None),
    ("git clean -f", _is_clean_force, 'git clean -fd -- <dir>     # 只清理指定目錄'),
    (
        "git restore .",
        _is_restore_wipe,
        'git restore -- <file>      # 只還原指定檔案\n'
        'git restore --staged .     # 僅動 index，不動 working tree，風險不同',
    ),
    ("git switch -f", _is_switch_wipe, None),
    ("git submodule foreach", _is_submodule_wipe, None),
]


def _wipe_invocations(command: str, cwd: str) -> Optional[List[GitInvocation]]:
    """會清空工作區的 git 呼叫；命令無法切分回 None。僅任意位置命中者一律列入。"""
    invocations = find_git_invocations(command, _WIPE_SUBCOMMANDS, base_dir=cwd, scan=True)
    if invocations is None:
        return None
    return [inv for inv in invocations if inv.via_scan or _discards(inv.subcommand, inv.args)]


def _undecided_target(command: str, wipes: Optional[List[GitInvocation]]) -> Optional[str]:
    """判不出清空操作作用在哪個 checkout 時回傳原因，判得出回 None。

    無法切分的命令只在出現清空類子命令的字樣時算判不出；其餘沿用既有的狀態判定。
    """
    if wipes is None:
        return "命令無法切分" if _WIPE_WORD_RE.search(command) else None
    if _EXPORTED_GIT_DIR_RE.search(command):
        return "以 export 改寫 GIT_DIR 類變數"
    for inv in wipes:
        if inv.dir_unknown or _EXPANDED_PATH_CHARS.intersection(inv.effective_dir or ""):
            return "目錄含變數、萬用字元、折返，或前面的 cd 不一定執行"
        prefix = inv.statement[:inv.subcommand_index]
        if is_undecided(inv) or any("core.worktree" in tok for tok in prefix):
            return "以 GIT_DIR、--git-dir、--work-tree 或 core.worktree 指定目標"
        wrapper = prefix[:next((i for i, tok in enumerate(prefix) if os.path.basename(tok) == "git"), 0)]
        if "env" in map(os.path.basename, wrapper) and any(map(_ENV_CHDIR_TOKEN_RE.match, wrapper)):
            return "以 env -C 切換目錄"
    return None


def _detect_operation(command: str) -> Optional[Tuple[str, Optional[str]]]:
    """依序檢查各種全工作區破壞性操作，回傳 (操作名稱, 安全形式提示) 或 None。

    偵測改以 `find_git_invocations`（lib.git_command_parse）取得結構化 git
    呼叫，只在「命令位置 token」（實際要執行的子命令與其旗標）上比對，不再
    對命令字串原文做全文 regex search——後者會誤判引號內的參數值（如
    `ticket create --why "...以 git stash 暫存..."`）為真實要執行的操作。
    `find_git_invocations` 內部已處理 heredoc 剝離（ticket append-log 引用
    一段含操作名稱的日誌原文屬 CLI 引數資料，不是實際命令，不應觸發），五個
    偵測器各自呼叫，此處不需重複剝離。

    進入五個偵測器之前先以 `contains_git_word()` 短路：命令完全不含獨立的
    `git` 字樣時，不可能是真實 git 呼叫，直接回傳 None——即使命令內嵌的
    非 git 程式碼（如 `python3 -c` 讀 ticket md 內文）使 shlex tokenize
    失敗，也不會誤觸發各偵測器內部「解析失敗即保守視為命中」的預設。
    與 `bare-commit-guard-hook.py`／`bash-git-protected-branch-guard-
    hook.py`／`commit-stage-guard-gate-hook.py` 等既有 hook 的短路慣例
    一致（見檔案頂端「2026-09：補上 contains_git_word 前置短路」背景段）。
    """
    if not command:
        return None
    if not contains_git_word(command):
        return None
    if find_git_invocations(command, _WIPE_SUBCOMMANDS, scan=True) is None:
        # 切詞失敗：五個偵測器都會保守命中，排第一的 stash 會被當成操作名稱，
        # 訊息與命令內容無關。改回報「無法判定子命令」，阻擋判定不變。
        return UNPARSEABLE_OPERATION, None
    for name, detector, safe_hint in _OPERATIONS:
        if detector(command):
            return name, safe_hint
    return None


_SINGLE_SUBSHELL_RE =re.compile(r"^\(\s*cd\s+[^\s()]+\s*&&[^()]*\)$")


def _run_rev_parse(target_dir: str, *flags: str) -> Optional[List[str]]:
    """在 target_dir 執行 `git rev-parse <flags>`，回傳輸出行；任何失敗回傳 None。"""
    try:
        result = subprocess.run(
            ["git", "-C", target_dir, "rev-parse", *flags],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logging.getLogger("workspace-wipe-guard").warning(
            "git rev-parse %s 失敗（fail-open 回傳 None）: cwd=%s, %s: %s",
            " ".join(flags), target_dir, type(e).__name__, e,
        )
        return None
    if result.returncode != 0:
        return None
    return result.stdout.splitlines()


def _resolve_rev_parse_paths(base_dir: str, *flags: str) -> Optional[List[str]]:
    """`git -C base_dir rev-parse <flags>`，每行以 base_dir 為基準 resolve 成絕對路徑。

    輸出行數與 flags 不符（含舊版 git 多印選項字面）視為失敗回傳 None。
    """
    lines = _run_rev_parse(base_dir, *flags)
    if not lines or len(lines) != len(flags):
        return None
    return [os.path.normpath(os.path.join(base_dir, line)) for line in lines]


# 目標歸屬（_classify_target 的回傳值第一欄）
TARGET_OTHER_REPO = "other"
TARGET_LINKED_WORKTREE = "linked"
TARGET_MAIN_REPO = "main"


def _same_path(a: str, b: str) -> bool:
    """同一個檔案或目錄；samefile 另認得大小寫不同的同一路徑。"""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.realpath(a) == os.path.realpath(b)


def _belongs_to(git_common_dir: Optional[str], checkout_root: Optional[Path]) -> bool:
    """git_common_dir 是否就是 checkout_root 所屬 repo 的 common dir；任一方查不到回 False。"""
    common = None if checkout_root is None else common_dir(str(checkout_root))
    return bool(git_common_dir and common) and _same_path(git_common_dir, common)


def _classify_target(
    target_dir: str, project_root: Path, cwd: str, logger: logging.Logger,
    host_root: Optional[Path] = None,
) -> Tuple[str, Optional[str]]:
    """判斷 target_dir 的歸屬：(歸屬, linked worktree 的根)。

    以 `git -C <dir> rev-parse --show-toplevel --git-common-dir` 與專案根比對：
    - toplevel 與 common dir 皆不同：其他 repo（TARGET_OTHER_REPO）
    - toplevel 不同、common dir 相同：主 repo 的 linked worktree（TARGET_LINKED_WORKTREE，
      第二欄為該 worktree 的根），是否放行由呼叫端依派發綁定判定
    - 其餘：主 repo（TARGET_MAIN_REPO）

    host_root 為專案主 repo。session 位於另一個 repo 時，目標屬於專案 repo 也不算其他 repo。

    任何無法解析的情形（含 shell 變數／命令替換／`~`、目錄不存在、git 執行
    失敗、專案根本身無法解析）一律歸為主 repo（fail-closed）。
    """
    if any(ch in target_dir for ch in ("$", "`", "~", "*", "?")):
        logger.info("目標 repo 解析: dir=%s 含 shell 展開語法，無法解析，視為主 repo", target_dir)
        return TARGET_MAIN_REPO, None
    base = target_dir if os.path.isabs(target_dir) else os.path.join(cwd, target_dir)
    # 不用 --path-format=absolute：需 git 2.31，舊版把選項原樣印成第一行（rc=0）使欄位錯位。
    # --show-toplevel 恆為絕對；--git-common-dir 可能相對，以 -C 目錄為基準 resolve。
    flags = ("--show-toplevel", "--git-common-dir")
    target = _resolve_rev_parse_paths(base, *flags)
    main = _resolve_rev_parse_paths(str(project_root), *flags)
    if not target or not main:
        logger.info("目標 repo 解析: dir=%s 解析失敗，視為主 repo（fail-closed）", target_dir)
        return TARGET_MAIN_REPO, None
    same_top = _same_path(target[0], main[0])
    same_common = _same_path(target[1], main[1]) or _belongs_to(target[1], host_root)
    if not same_top and not same_common:
        kind, label = TARGET_OTHER_REPO, "其他 repo（放行）"
    elif not same_top:
        kind, label = TARGET_LINKED_WORKTREE, "主 repo 的 linked worktree（依派發綁定判定）"
    else:
        kind, label = TARGET_MAIN_REPO, "主 repo（維持判定）"
    logger.info("目標 repo 解析: dir=%s toplevel=%s 歸屬=%s", target_dir, target[0], label)
    return kind, (target[0] if kind == TARGET_LINKED_WORKTREE else None)


def _resolve_target_is_other_repo(
    target_dir: str, project_root: Path, cwd: str, logger: logging.Logger
) -> bool:
    """target_dir 是否為與本專案主 repo 無關的另一個 repo（linked worktree 不算）。"""
    return _classify_target(target_dir, project_root, cwd, logger)[0] == TARGET_OTHER_REPO


def _read_dispatches_strict(project_root: Path) -> List[dict]:
    """讀派發條目；狀態檔存在但讀不到、不是合法 JSON 或缺 dispatches 清單時拋例外。

    不用 dispatch_tracker 的寬鬆讀取：它在這些情形回傳空清單（與「沒有派發」同形），
    記錄損毀就會放行。讀取時確定檔案不存在才視為沒有派發；不先問 exists()，它在
    目錄沒有權限或路徑中段不是目錄時也可能回 False。
    """
    try:
        content = get_state_file_path(project_root).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []  # 沒有派發過
    data = json.loads(content)
    dispatches = data.get("dispatches") if isinstance(data, dict) else None
    if not isinstance(dispatches, list):
        raise ValueError("dispatch-active.json 缺 dispatches 清單")
    return dispatches


def _linked_worktrees_unbound(
    roots: List[str], project_root: Path, logger: logging.Logger
) -> bool:
    """每個 linked worktree 根都沒有綁定的派發條目、且只有刪除變更時回傳 True。

    綁定判定沿用 filter_dispatches_for_checkout：work_checkout 指向該根的條目，
    以及 work_checkout 不明（空、缺欄位、路徑無法解析）的條目都會保留，保留任一
    即視為綁定。計入全部條目，不排除孤兒（/clear 後子代理與背景命令仍可能寫檔，
    見 dispatch_scope.exclude_orphan_confirmed 的已知限制）。

    取捨（fail-closed）：讀取派發記錄失敗回傳 False，維持主 repo 的判定。
    """
    try:
        dispatches = _read_dispatches_strict(project_root)
    except Exception:
        logger.warning(
            "讀取 dispatch-active.json 失敗，無法判定 linked worktree 綁定，維持主 repo 判定",
            exc_info=True,
        )
        return False
    for root in roots:
        bound = filter_dispatches_for_checkout(dispatches, Path(root))
        if bound:
            logger.info(
                "linked worktree 有綁定或位置不明的派發條目，維持主 repo 判定: root=%s tickets=%s",
                root,
                [d.get("ticket_id") if isinstance(d, dict) else None for d in bound],
            )
            return False
        if not _worktree_has_only_deletions(root, logger):
            return False
    return True


def _worktree_has_only_deletions(root: str, logger: logging.Logger) -> bool:
    """worktree 的變更只有 tracked 檔的刪除（或沒有變更）時回傳 True。

    各線 session 直接在自己的 worktree 工作、不經派發條目，「沒有派發綁定」
    不代表沒人在用；只有刪除時，清空操作（stash、checkout、reset --hard、
    restore、不帶 -x／-X 的 clean）只會還原或暫存已刪除的檔案，不會損失內容。
    修改、新增、改名、未追蹤檔都回傳 False。status 非 0、逾時或例外回傳
    False（fail-closed）。
    """
    try:
        result = subprocess.run(
            ["git", "-C", root, "--no-optional-locks", "status", "--porcelain",
             "--untracked-files=all"],
            capture_output=True,
            text=True,
            timeout=_STATUS_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning(
            "linked worktree status 讀取失敗，維持主 repo 判定: root=%s %s: %s",
            root, type(e).__name__, e,
        )
        return False
    if result.returncode != 0:
        logger.warning(
            "linked worktree status 結束碼 %d，維持主 repo 判定: root=%s", result.returncode, root
        )
        return False
    others = [ln for ln in result.stdout.splitlines() if ln and ln[:2] not in _DELETION_ONLY_STATUS]
    if others:
        logger.info(
            "linked worktree 有刪除以外的變更，維持主 repo 判定: root=%s 例=%s", root, others[:3]
        )
        return False
    return True


def _command_targets_outside_main_tree(
    command: str, project_root: Path, cwd: str, logger: logging.Logger,
    host_root: Optional[Path] = None,
) -> Optional[List[str]]:
    """命令中所有清空工作區類 git 呼叫的目標都不是主 repo 本身時，回傳其中 linked
    worktree 的根（去重，可為空清單）；否則回傳 None。

    目標來源：`git -C <dir>`，或同命令中先前語句的 `cd <dir>`（涵蓋
    `(cd <dir> && git ...)`）。兩者皆無 = cwd 隱含形式，視為主 repo。

    取捨（fail-closed）：解析失敗、無任何可辨識呼叫、或任一呼叫目標為主 repo
    時回傳 None，維持原保守判定——本守衛防不可逆資料遺失，寧可誤擋 scratch
    repo 上的命令，也不放行無法確認的目標。
    """
    statements = parse_command_statements(command)
    invocations = _wipe_invocations(command, cwd)
    if invocations and any(inv.via_scan for inv in invocations):
        return None  # 命令位置找不到，辨識不確定
    if not statements or not invocations:
        return None
    # cd 作用域：tokenizer 會丟括號，無法得知子 shell 何時結束，故含括號時
    # 只接受「整個命令恰為單一 ( cd X && ... ) 且內部無其他括號」，其餘不採用
    # cd 推導（fail-closed，視為主 repo）。
    cd_scope_known = "(" not in command and ")" not in command
    if not cd_scope_known:
        cd_scope_known = bool(_SINGLE_SUBSHELL_RE.match(command.strip()))
    cd_by_statement = {}
    current_cd = None
    for stmt in statements:
        if len(stmt) >= 2 and stmt[0] == "cd":
            # 相對路徑或 `-` 無法可靠解析，標為無法解析
            current_cd = stmt[1] if os.path.isabs(stmt[1]) else "$"
            continue
        if not cd_scope_known:
            current_cd = None
        key = tuple(stmt)
        if key in cd_by_statement and cd_by_statement[key] != current_cd:
            cd_by_statement[key] = "$"  # 同語句在不同目錄重複出現：無法區分，視為無法解析
        else:
            cd_by_statement[key] = current_cd
    linked_roots: List[str] = []
    for inv in invocations:
        target_dir = inv.dash_c_path or cd_by_statement.get(tuple(inv.statement))
        if not target_dir:
            return None
        if inv.dash_c_path and cd_by_statement.get(tuple(inv.statement)):
            return None  # -C 與 cd 併用：相對路徑組合語意不處理，視為主 repo
        kind, root = _classify_target(target_dir, project_root, cwd, logger, host_root)
        if kind == TARGET_MAIN_REPO:
            return None
        if kind == TARGET_LINKED_WORKTREE and inv.subcommand == "clean" and any(
            _CLEAN_IGNORED_FLAG_TOKEN_RE.match(tok) for tok in inv.args
        ):
            # clean -x／-X 會刪 ignored 檔，status 不列 ignored，「只有刪除」條件涵蓋不到，不放寬
            logger.info("linked worktree 的 git clean 帶 -x／-X，不適用放寬，視為主 repo: dir=%s", target_dir)
            return None
        if kind == TARGET_LINKED_WORKTREE and root not in linked_roots:
            linked_roots.append(root)
    return linked_roots


def _has_uncommitted_or_untracked(directory: str, logger: logging.Logger) -> bool:
    """有未提交或未追蹤內容；查不到視為有（clean 會刪未追蹤檔）。"""
    try:
        return bool(get_uncommitted_files_strict(cwd=directory))
    except (GitStatusError, OSError) as exc:
        logger.warning("獨立 repo status 讀取失敗，視為有未提交內容: %s: %s", directory, exc)
        return True


def _remind_uncommitted(directories: List[str], logger: logging.Logger) -> None:
    """放行的獨立 repo 有未提交內容（或查不到）時提醒模型；都乾淨時不輸出。"""
    dirty = [d for d in dict.fromkeys(directories) if _has_uncommitted_or_untracked(d, logger)]
    if dirty:
        logger.info("decision=remind reason=independent_repo_dirty targets=%s", dirty)
        emit_hook_output("PreToolUse", _INDEPENDENT_DIRTY_NOTE.format("\n".join(f"  {d}" for d in dirty)))


def _get_active_dispatch_count(
    project_root: Path, logger: logging.Logger
) -> Optional[int]:
    """取得目前活躍派發數。

    讀取失敗（JSON 損毀、檔案不可讀等）時回傳 None，代表「無法判定並行
    狀態」。呼叫端須採保守處理（視為並行期阻擋），不得 fallback 為非並行
    期放行——讀檔失敗與「確實無並行派發」是兩種不同狀態，若把前者當成
    後者，等同讀檔失敗即靜默降級為不設防，與本守衛防止資料遺失的目的
    相悖。

    存活語意：計入陣列中所有 entry，
    不檢視個別 entry 的 `turn_ended_at` 欄位。SubagentStop 只標記回合
    結束、不刪除 entry（代理人 idle 期間仍可能存活並繼續工作），entry
    存在本身即代表「未被確認終止」，是刻意保守的判斷（見
    `.claude/lib/dispatch_tracker.py` 模組 docstring「turn_ended_at 欄位」
    段）。
    """
    try:
        return len(_read_dispatches_strict(project_root))
    except Exception:
        logger.warning(
            "讀取 dispatch-active.json 失敗，無法判定並行狀態，保守視為並行期",
            exc_info=True,
        )
        return None


def _has_main_repo_uncommitted_tracked_changes(
    project_root: Path,
    logger: logging.Logger,
    failure_sink: Optional[List[str]] = None,
) -> Optional[bool]:
    """檢查主 repo 是否有未提交的 tracked 檔案變更（不含未追蹤新檔案）。

    僅計入 tracked 檔案的未提交變更（modified / staged 等），未追蹤新檔案
    （`??`）不計入——理由見檔案頂端「背景」章節「tracked」限定說明。

    讀取失敗（git status 執行異常等）時回傳 None，代表「無法判定」，呼叫端
    須採保守處理（視為有未提交變更、阻擋），理由同 `_get_active_dispatch_
    count`：讀檔失敗與「確實乾淨」是兩種不同狀態，若把前者當成後者，等同
    讀檔失敗即靜默降級為不設防，與本守衛防止資料遺失的目的相悖。
    """
    try:
        files = get_uncommitted_files_strict(cwd=str(project_root))
    except (GitStatusError, OSError) as exc:
        logger.warning(
            "讀取主 repo git status 失敗，無法判定是否有未提交變更，保守視為有變更",
            exc_info=True,
        )
        if failure_sink is not None:
            failure_sink.append(str(exc))
        return None
    return any(not f.is_untracked for f in files)


def _roots_to_check(
    wipes: Optional[List[GitInvocation]], action_root: Path, project_root: Path
) -> List[str]:
    """要檢查的 checkout 根：清空操作作用的 checkout，最後一律加上 session 所在 checkout。

    其他 repo 與判不出、不存在的目錄不列入。只看真正清空的呼叫，同命令的 `stash list` 等不影響判定。
    一律加上 session 的理由：未追蹤檔不算未提交變更，但 clean 會刪、`reset --hard <ref>` 等會以 ref 的
    同名檔覆寫，目標看起來乾淨也會遺失。
    """
    roots = [root for root in map(invocation_checkout, wipes or []) if root is not None and any(
        _belongs_to(common_dir(root), owner) for owner in (action_root, project_root))]
    return list(dict.fromkeys([*roots, os.path.realpath(action_root)]))


def _cd_target_missing(inv: GitInvocation) -> bool:
    """目錄來自 cd 且不存在：cd 失敗後 git 可能仍在原目錄執行（-C 則是 git 本身失敗）。"""
    return bool(inv.effective_dir) and not inv.dash_c_paths and not os.path.isdir(inv.effective_dir)


def _dirty_checkout(
    roots: List[str], logger: logging.Logger, failure_sink: List[str]
) -> Tuple[Optional[bool], str]:
    """依序檢查，回傳第一個有未提交變更（True）或讀不到狀態（None）的 checkout；都沒有回 (False, 首個)。"""
    for root in roots:
        state = _has_main_repo_uncommitted_tracked_changes(Path(root), logger, failure_sink)
        if state is None or state:
            return state, root
    return False, roots[0]


def _build_deny_message(
    op_name: str,
    safe_hint: Optional[str],
    dispatch_count: Optional[int],
    main_repo_dirty: Optional[bool],
    parse_cause: Optional[str] = None,
    status_error: Optional[str] = None,
    undecided: Optional[str] = None,
    checked: str = "主 repo",
) -> str:
    """組出 DENY 訊息：操作名稱 + 觸發理由（可多條）+ 安全替代。

    觸發理由為 OR 關係，成立的每一條都要出現在訊息中，不虛構未成立的理由
    （如僅主 repo 髒污觸發時，訊息不得聲稱「並行派發中」）。dispatch_count /
    main_repo_dirty 為 None 代表對應狀態讀取失敗，訊息改為說明「保守阻擋」
    而非引用不存在的數值。
    """
    reasons = []
    if dispatch_count is None:
        reasons.append(
            "並行派發中：無法讀取並行派發記錄（.claude/dispatch-active.json 讀取"
            "失敗），保守視為並行期阻擋"
        )
    elif dispatch_count > 0:
        reasons.append(
            f"並行派發中：目前有 {dispatch_count} 個實作代理人正在派發中"
            "（.claude/dispatch-active.json 有活躍記錄）"
        )
    if main_repo_dirty is None:
        reasons.append(
            f"{checked} 有未提交變更：git status 執行失敗"
            + (f"（原因：{status_error}）" if status_error else "")
            + "，無法確認有無未提交變更，保守視為有未提交變更；"
            "排除失敗原因（git 可用、路徑為 git repo、index 未損壞）後請重試"
        )
    elif main_repo_dirty:
        reasons.append(
            f"{checked} 有未提交變更：{checked} 存在未提交的 tracked 檔案變更"
        )
    if undecided is not None:
        reasons.append(
            f"判不出這個操作作用在哪個 checkout（{undecided}），那裡可能有未提交內容；"
            "改以字面絕對路徑指定：git -C <abs> <操作>"
        )
    if parse_cause is not None:
        reasons.append(
            "命令無法確認為安全：保守視為命中本操作。" + explain_parse_cause(parse_cause)
        )
    reason_block = "\n".join(f"  - {r}" for r in reasons)

    if safe_hint:
        indented = "\n".join(f"  {line}" for line in safe_hint.splitlines())
        safe_hint_block = f"{indented}\n\n"
    else:
        safe_hint_block = ""
    return (
        f"[全工作區破壞性操作被阻擋：{op_name}]\n\n"
        f"理由：\n{reason_block}\n\n"
        "此操作會影響整個工作區，移除或覆寫尚未 commit 的變更——且無版本"
        "可還原（不同於裸 commit，stash/checkout/reset/clean/restore 動到"
        "的是未進版本控制的內容，reflog 也救不了）。\n\n"
        f"{safe_hint_block}"
        "若目的是隔離觀測（如量測修復前後基線、失敗歸因鑑別），改用不影響"
        "共用工作區的方式：\n"
        "  git worktree add ../baseline-check <ref>   # 獨立工作區跑基線對照\n"
        "  git diff -- <file>                          # 單檔 diff 對照，免動工作區\n\n"
        "確需執行本操作（刻意行為，且已確認不影響其他代理人）時，先確認"
        f"{checked} 已無未提交變更（git status 乾淨），且 dispatch-active.json"
        "目前無活躍記錄或已等待其他代理人完成後再執行。\n"
    )


def _build_warn_message(op_name: str) -> str:
    """組出「非並行期且主 repo 乾淨」時的 WARN 提醒訊息（exit 0，不阻擋）。"""
    return (
        f"[提醒] 偵測到全工作區破壞性操作：{op_name}。"
        "目前無並行派發活躍記錄且被檢查的 checkout 無未提交變更，本次放行；建議並行"
        "派發期間改用 git worktree 或單檔 diff 對照，避免誤動他人未 commit "
        "的變更。\n"
    )


def main() -> int:
    """Hook 主邏輯：並行期 OR 主 repo 有未提交 tracked 變更 -> DENY，兩者皆否 -> WARN。"""
    logger = setup_hook_logging("workspace-wipe-guard")

    try:
        input_data = read_json_from_stdin(logger)
    except (json.JSONDecodeError, EOFError):
        logger.warning("無法解析 stdin JSON，放行")
        return 0

    if not input_data:
        return 0

    tool_name = input_data.get("tool_name", "")
    if tool_name != "Bash":
        return 0

    tool_input = input_data.get("tool_input") or {}
    command = _REDIRECT_BEFORE_SUBCOMMAND_RE.sub(r"\1", tool_input.get("command", "") or "")

    detected = _detect_operation(command)
    if detected is None:
        logger.debug("命令不含全工作區破壞性操作，放行")
        return 0

    op_name, safe_hint = detected
    project_root = get_project_root()  # dispatch 狀態（SR）仍讀主 repo
    # payload 無 cwd 時直接用 project_root，避免 helper 的 stderr 噪音
    action_root = (
        get_action_root(input_data, project_root) if input_data.get("cwd") else project_root
    )  # 本 repo 歸屬與未提交檔（AR）
    cwd = str(input_data.get("cwd") or os.getcwd())
    wipes = _wipe_invocations(command, cwd)
    undecided = _undecided_target(command, wipes)
    linked_roots = None if undecided else _command_targets_outside_main_tree(
        command, action_root, cwd, logger, project_root)
    if linked_roots is not None and not linked_roots:
        logger.info("命令目標為非主 repo，不套用主 repo 狀態條件，放行（操作=%s）", op_name)
        _remind_uncommitted([inv.effective_dir for inv in wipes if inv.effective_dir], logger)
        return 0
    if linked_roots and _linked_worktrees_unbound(linked_roots, project_root, logger):
        logger.info(
            "命令目標為無綁定派發的 linked worktree，不套用主 repo 狀態條件，放行（操作=%s，root=%s）",
            op_name,
            ",".join(linked_roots),
        )
        return 0
    logger.info("命令目標為主 repo、有綁定的 linked worktree 或無法解析，維持既有判定（操作=%s）", op_name)
    dispatch_count = _get_active_dispatch_count(project_root, logger)
    status_failures: List[str] = []
    roots = _roots_to_check(wipes, action_root, project_root)
    main_repo_dirty, checked_root = _dirty_checkout(roots, logger, status_failures)
    note = checked_checkout_note(checked_root, undecided is not None or wipes is None)

    if any(map(_cd_target_missing, wipes or [])):
        note = checked_checkout_note(checked_root, undecided=True)

    is_parallel = dispatch_count is None or dispatch_count > 0
    is_main_repo_dirty = main_repo_dirty is None or main_repo_dirty

    if undecided or is_parallel or is_main_repo_dirty:
        logger.warning(
            "全工作區破壞性操作被阻擋（操作=%s，判不出目標=%s，活躍派發數=%s，主 repo 未提交變更=%s）",
            op_name,
            undecided or "否",
            "未知(讀取失敗，保守阻擋)" if dispatch_count is None else dispatch_count,
            "未知(讀取失敗，保守阻擋)" if main_repo_dirty is None else main_repo_dirty,
        )
        parse_cause = classify_parse_cause(
            find_git_invocations(command, _WIPE_SUBCOMMANDS, scan=True)
        )
        print(
            _build_deny_message(
                op_name,
                safe_hint,
                dispatch_count,
                main_repo_dirty,
                parse_cause,
                status_failures[0] if status_failures else None,
                undecided,
                "主 repo" if _same_path(checked_root, str(project_root)) else "被檢查的 checkout",
            ) + note,
            file=sys.stderr,
        )
        return 2

    logger.info("非並行期且主 repo 乾淨，全工作區破壞性操作 WARN 放行（操作=%s）", op_name)
    print(_build_warn_message(op_name) + note, file=sys.stderr)
    return 0


if __name__ == "__main__":
    # fail_closed=True：本守衛防的是不可逆資料遺失，執行期異常時應保守 DENY
    # （exit 2）而非 fail-open 放行（見 lib.hook_logging.run_hook_safely）。
    sys.exit(run_hook_safely(main, "workspace-wipe-guard", fail_closed=True))

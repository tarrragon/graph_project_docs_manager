#!/usr/bin/env python3
"""
隔離索引 CAS 合併引擎

merge_branch_cas 是合併主流程的唯一入口；CheckResult／PreMergeCheck 為合併前檢查掛點的型別，
MergeOutcome 為結果。_sleep／_clock 是測試接縫，只在本模組替換，不 re-export。
"""

import contextlib
import errno
import os
import shlex
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, ContextManager, NamedTuple, Optional

try:
    from .constants import DEFAULT_BASE_BRANCH
    from .gate_snapshot import _sigterm_as_interrupt
    from .messages import MergeMessages
except ImportError:
    # Fallback when running with scripts/ on sys.path (test 與直接執行情境)
    from constants import DEFAULT_BASE_BRANCH
    from gate_snapshot import _sigterm_as_interrupt
    from messages import MergeMessages

def resolve_main_checkout_root(active_root: str) -> str:
    """merge 與 cleanup 共用的主 checkout 根（MR）：由 active_root（AR）推得，解析失敗退回 AR。

    CAS repo、MergeGate 根與 worktree-merge.log 都取 MR，sibling WT 內執行時兩端才落在同一份日誌。
    lib 載入來源（sys.path 的 .claude）刻意維持 AR：它是「執行中的框架程式碼」，
    隨呼叫端所在 checkout 決定；MR 是「共用的 git 狀態與日誌」，兩者語意不同，不一併改動。
    """
    from lib.hook_base import get_main_checkout_root  # 延後匯入：scripts 載入時 .claude 尚未進 sys.path

    main_root = get_main_checkout_root(active_root)
    return str(main_root) if main_root else active_root


# ===== 隔離索引 CAS 合併 =====
#
# 為何不用 `git merge`：它先寫共用 index 與工作區、最後才 update_ref；HEAD 被並行推進時
# update_ref 失敗，留下 MERGE_HEAD 與 staged 結果。此處全程只寫物件庫，ref 以 CAS 一步推進，
# 成功之後才碰共用 index。合併結果由 `git merge-tree --write-tree` 計算（不使用任何 index），
# 檔案清單一律走 NUL 分隔輸出，不經 shell 字詞切分。

_NUL = b"\0"
_ZERO_SHA_CHAR = "0"
_SHA_HEX_LEN = 40
_GIT_TIMEOUT_SECONDS = 60
_CONFLICT_DETAIL_MAX_CHARS = 500
# 重試預算複製自 .claude/skills/ticket/ticket_system/lib/git_utils.py 的
# retry_commit_attempt（worktree 套件以檔案路徑載入，無法 import ticket_system）：
# 前 _RETRY_MIN 次必做；其後額外重試須累計等待 <= _RETRY_BUDGET_SECONDS 且牆鐘 <= _RETRY_WALL_CAP_SECONDS。
_RETRY_BACKOFF_SECONDS = (0.5, 1.0, 2.0)
_RETRY_MIN = 3
_RETRY_BUDGET_SECONDS = 5.0
_RETRY_WALL_CAP_SECONDS = 20.0
# main 只被豁免路徑（票面等）推進的重試不計入上列預算，改受獨立上限：次數與牆鐘。
# 各線並行寫票時 main 每數秒被推進一次，舊上限（10 次／120 秒）先於靜止空檔用盡；
# 牆鐘預算放長為主上限，次數僅作失控保險。
_EXEMPT_RETRY_MAX = 200
_EXEMPT_WALL_CAP_SECONDS = 600.0
EXEMPT_RETRY_LIMIT = ("豁免路徑推進重試超過上限 {limit} 次或牆鐘 {wall} 秒（視窗內 main 被豁免路徑推進 {advances} 次，"
                      "單次嘗試最長 {slowest:.2f} 秒），已中止；最後一次失敗原因：{error}")
ExemptPredicate = Callable[[str], bool]
_RETRYABLE_MARKERS = ("index.lock", "cannot lock ref", "is at", "reference already exists")
# 測試接縫：只替換這兩個名稱，不改寫全域 time
_sleep = time.sleep
_clock = time.monotonic
_ISOLATED_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")
_LOG_FILE = os.path.join(".claude", "logs", "worktree-merge.log")  # 與 merge_gate._LOG_FILE 同一份日誌


# 套件結果類別：處置與結果標籤只看類別；理由文字只供人讀，不用來判定
KIND_GREEN = "green"
KIND_RED = "red"  # 套件實跑失敗
KIND_UNDETERMINED = "undetermined"  # 卡住或總時長逾時
KIND_NOT_EXECUTED = "not_executed"  # 名額閘門放棄等待，測試沒有開始跑
# 不是套件紅燈的失敗（狀態污染、缺生成產物、宣告格式錯誤、檢查端例外、合併衝突、CAS 耗盡等）：處置同 red
KIND_ABORTED = "aborted"
KIND_ENV_ERROR = "env_error"  # 磁碟寫滿、記憶體不足等環境失敗：沒有可歸咎的結果

# 中止原因：只有 aborted 的結束行會印出，由產生中止的位置給值
CAUSE_OTHER = "other"
CAUSE_CONFLICT = "conflict"
CAUSE_CAS_EXHAUSTED = "cas_exhausted"
CAUSE_STATE_POLLUTION = "state_pollution"
CAUSE_MISSING_ARTIFACT = "missing_artifact"
CAUSE_DECLARATION = "declaration"
CAUSE_ALREADY_MERGED = "already_merged"

_ENV_ERRNOS = (errno.ENOSPC, errno.ENOMEM)


class SuiteVerdict(NamedTuple):
    """一次檢查的結果。恆為真值（非空 tuple），判斷綠燈一律看 kind。"""

    kind: str
    reason: str = ""
    cause: str = CAUSE_OTHER


GREEN = SuiteVerdict(KIND_GREEN)

# 理由文字的起頭標記與字樣，供人讀
UNDETERMINED_MARKER = "[未判定]"
SLOT_WAIT_TIMEOUT_TEXT = "等待本機名額逾時"
ENV_ERROR_ADVICE = "先處理環境再重送，不是程式問題"


@dataclass(frozen=True)
class CheckResult:
    """合併前檢查的回傳值。passed 為 False 時 reason 會被印出，合併中止且不寫任何 ref。"""

    passed: bool
    reason: str = ""
    kind: str = ""  # 未給時依 passed 推定：通過為 green，不通過為 aborted
    cause: str = CAUSE_OTHER

    def __post_init__(self) -> None:
        if not self.kind:
            object.__setattr__(self, "kind", KIND_GREEN if self.passed else KIND_ABORTED)


def is_undetermined(kind: str) -> bool:
    """未判定（卡住或總時長逾時）：不是紅燈，不對半、不歸咎任何一張票。"""
    return kind == KIND_UNDETERMINED


def is_not_executed(kind: str) -> bool:
    """測試未執行（名額閘門放棄等待）：不是紅燈，不對半、不歸咎任何一張票。"""
    return kind == KIND_NOT_EXECUTED


def is_env_error(kind: str) -> bool:
    """環境錯誤：不是紅燈，不對半、不歸咎任何一張票。"""
    return kind == KIND_ENV_ERROR


def has_no_result(kind: str) -> bool:
    """套件沒有可歸給任何提交的結果（未判定、未執行、環境錯誤）。"""
    return is_undetermined(kind) or is_not_executed(kind) or is_env_error(kind)


# 簽名：(merge_commit_sha, target_ref, expected_old_sha, attempt) -> CheckResult
# 時機：commit-tree 之後、update-ref 之前，每次 CAS 嘗試都呼叫（attempt 從 1 起算）。
# commit 已在物件庫但無 ref 指向，檢查端可 `git worktree add --detach <path> <merge_commit_sha>`。
PreMergeCheck = Callable[[str, str, str, int], CheckResult]


@dataclass
class MergeOutcome:
    """merge_branch_cas 的結果。ok=False 時 HEAD 未動、未留任何 ref/MERGE_HEAD。"""

    ok: bool
    error: str = ""
    commit_sha: str = ""
    synced: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    attempts: int = 0
    own_files: Optional[list] = None  # 本批（呼叫端自己的分支）的檔；None＝未知，三平面核對全部視為本批
    via: str = ""  # 非空：由批次領導者（或閘門外的合併）寫入，本行程不重複同步；內容為來源說明
    mismatched: list = field(default_factory=list)  # 各段同步後立即核對時 index 與該段 commit 不一致的檔
    guard_stderr: str = ""  # 成功寫入時 reference-transaction hook 的 stderr 原文；批次依寫入順序串接
    kind: str = ""  # ok=False 時的結果類別（KIND_*）
    cause: str = CAUSE_OTHER  # kind 為 aborted 時的原因（CAUSE_*）


@dataclass
class BatchItem:
    """批次候選中的一張：分支、排隊時記錄的 head sha 與該票自己的合併訊息；ref 供掛點辨識（不透明）。"""

    branch: str
    branch_sha: str
    message: str
    ref: object = None


def _no_followed() -> Optional["MergeOutcome"]:
    return None


@dataclass
class BatchHooks:
    """merge_branch_cas 的批次掛點（全部由閘門端提供）。

    followed：取得名額後先呼叫，回 MergeOutcome 表示本票已被領導者處理，直接回報；None 表示自己合併。
    collect：領導者取得名額後呼叫，回可併入的 BatchItem（不含自己）。
    alive：每次寫入 ref 前確認該 follower 仍在排隊。
    seize／restore：寫入 ref 前搶下 follower 的認領（False＝follower 已撤回，不得寫入它）／寫入後歸還。
    on_refused／on_dropped：follower 被拒（附 SuiteVerdict）／退回單跑（衝突、已離場、批次失敗）。
    batch_id：本批識別字串。
    """

    followed: Callable[[], Optional["MergeOutcome"]] = _no_followed
    collect: Callable[[], list] = lambda: []
    alive: Callable[[BatchItem], bool] = lambda _item: True
    on_refused: Callable[[BatchItem, SuiteVerdict], None] = lambda _item, _verdict: None
    on_dropped: Callable[[BatchItem], None] = lambda _item: None
    seize: Callable[[BatchItem], bool] = lambda _item: True
    restore: Callable[[BatchItem], None] = lambda _item: None
    batch_id: Callable[[], str] = lambda: ""


def _git_raw(args: list, repo: str, input_bytes: Optional[bytes] = None):
    """在 repo 執行 git，回傳 CompletedProcess（bytes）。"""
    env = {k: v for k, v in os.environ.items() if k not in _ISOLATED_ENV_DROP}
    return subprocess.run(
        ["git", *args], cwd=repo, input=input_bytes, capture_output=True,
        env=env, timeout=_GIT_TIMEOUT_SECONDS,
    )


def _git_out(args: list, repo: str) -> tuple[bool, str]:
    """執行 git，回傳 (成功, stdout 去尾端空白 或 stderr)。"""
    proc = _git_raw(args, repo)
    if proc.returncode == 0:
        return True, proc.stdout.decode("utf-8", "replace").strip()
    return False, proc.stderr.decode("utf-8", "replace").strip()


def _is_retryable(error: str) -> bool:
    return any(marker in error for marker in _RETRYABLE_MARKERS)


def _retry_delay_allowed(attempts: int, waited: float, delay: float, start: float) -> bool:
    if attempts <= _RETRY_MIN:
        return True
    return waited + delay <= _RETRY_BUDGET_SECONDS and _clock() - start + delay <= _RETRY_WALL_CAP_SECONDS


def _moved_by_exempt_only(repo: str, ref: str, old_head: str, exempt: Optional[ExemptPredicate]) -> bool:
    """ref 自 old_head 推進後，old_head..新 head 的改動是否全在豁免路徑。"""
    if exempt is None:
        return False
    ok, new_head = _resolve_commit(ref, repo)
    if not ok or new_head == old_head:
        return False
    proc = _git_raw(["diff", "--name-only", "-z", old_head, new_head], repo)
    if proc.returncode != 0:
        return False
    return all(exempt(p.decode("utf-8", "replace")) for p in proc.stdout.split(_NUL) if p)


def _emit_cas_line(log_root: str, line: str) -> None:
    """[merge-cas] 行寫 stderr，並在有 log_root 時同行附加到 worktree-merge.log；日誌寫入失敗只警告。"""
    sys.stderr.write(line + "\n")
    if not log_root:
        return
    try:
        log = os.path.join(log_root, _LOG_FILE)
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")
    except OSError as exc:
        sys.stderr.write(f"[WARNING] worktree-merge 日誌寫入失敗：{exc}\n")


def _run_with_retry(attempt: Callable[[], tuple[str, str]], log_root: str = "",
                    box: Optional[dict] = None) -> tuple[str, str, int]:
    """attempt 回傳 (status, error)；status 為 'retry' 且錯誤屬暫時性競爭時退避重試。

    'retry_exempt'：main 只被豁免路徑推進，免退避、不計入 _RETRY_MIN／退避／牆鐘預算，
    改受 _EXEMPT_RETRY_MAX 次數與 _EXEMPT_WALL_CAP_SECONDS 牆鐘的獨立上限。
    回傳 (最終 status, error, 嘗試次數)。絕不移除任何鎖檔。
    box：給定時，因重試預算用盡而中止會寫入 box["cause"]。
    """
    start, waited, attempts, free = _clock(), 0.0, 0, 0
    exempt_start: Optional[float] = None  # 第一次 retry_exempt 回傳後才起算，首次嘗試（含合併前檢查）不計入
    slowest = 0.0
    while True:
        began = _clock()
        status, error = attempt()
        attempts += 1
        if status == "retry_exempt":
            free += 1
            took = _clock() - began
            slowest = max(slowest, took)
            start += took  # 豁免重試耗時不佔一般牆鐘預算
            _emit_cas_line(log_root, f"[merge-cas] 豁免推進重試 第 {attempts} 次嘗試，讀 main 到 update-ref 耗時 "
                                     f"{took:.2f} 秒，視窗內累計推進 {free} 次")
            if exempt_start is None:
                exempt_start = _clock()
            if free > _EXEMPT_RETRY_MAX or _clock() - exempt_start > _EXEMPT_WALL_CAP_SECONDS:
                if box is not None:
                    box["cause"] = CAUSE_CAS_EXHAUSTED
                return "abort", EXEMPT_RETRY_LIMIT.format(
                    limit=_EXEMPT_RETRY_MAX, wall=_EXEMPT_WALL_CAP_SECONDS, advances=free,
                    slowest=slowest, error=error), attempts
            continue
        if status != "retry":
            return status, error, attempts
        charged = attempts - free
        delay = _RETRY_BACKOFF_SECONDS[min(charged - 1, len(_RETRY_BACKOFF_SECONDS) - 1)]
        if not _is_retryable(error):
            return "abort", error, attempts
        if not _retry_delay_allowed(charged, waited, delay, start):
            if box is not None:
                box["cause"] = CAUSE_CAS_EXHAUSTED
            return "abort", error, attempts
        _sleep(delay)
        waited += delay


def _resolve_commit(ref: str, repo: str) -> tuple[bool, str]:
    return _git_out(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], repo)


def _compute_merge_tree(old_head: str, branch_sha: str, repo: str) -> tuple[bool, str]:
    """三方合併得到 tree；文字衝突或其他失敗回傳 (False, 說明)。不碰任何 index。"""
    proc = _git_raw(["merge-tree", "--write-tree", "-z", old_head, branch_sha], repo)
    parts = proc.stdout.split(_NUL)
    if proc.returncode == 0:
        return True, parts[0].decode()
    if proc.returncode == 1:
        detail = " ".join(p.decode("utf-8", "replace") for p in parts[1:] if p)
        return False, MergeMessages.CAS_CONFLICT.format(detail=detail[:_CONFLICT_DETAIL_MAX_CHARS])
    return False, proc.stderr.decode("utf-8", "replace").strip() or MergeMessages.CAS_MERGE_TREE_FAILED


def _run_pre_merge_check(
    check: Optional[PreMergeCheck], commit: str, ref: str, expected_old: str, attempt: int
) -> SuiteVerdict:
    """回傳 GREEN 表示通過，否則為中止的類別與理由。檢查回傳失敗或拋例外皆視為不通過。"""
    if check is None:
        return GREEN
    try:
        result = check(commit, ref, expected_old, attempt)
    except Exception as exc:  # 檢查端故障不可放行合併；理由經 MergeOutcome.error 輸出
        reason = MergeMessages.CAS_CHECK_RAISED.format(error=exc)
        if isinstance(exc, OSError) and exc.errno in _ENV_ERRNOS:
            return SuiteVerdict(KIND_ENV_ERROR, f"{reason}\n  環境錯誤；{ENV_ERROR_ADVICE}")
        return SuiteVerdict(KIND_ABORTED, reason)
    if result.passed:
        return GREEN
    return SuiteVerdict(result.kind, result.reason or MergeMessages.CAS_CHECK_FAILED, result.cause)


def _abort_cause(why: str) -> str:
    """由本模組自己產生的中止說明取原因值（衝突與已合併各有固定的訊息開頭）。"""
    for template, cause in ((MergeMessages.CAS_CONFLICT, CAUSE_CONFLICT),
                            (MergeMessages.CAS_ALREADY_MERGED, CAUSE_ALREADY_MERGED)):
        if why.startswith(template.split("{")[0]) and why.endswith(template.rsplit("}", 1)[-1]):
            return cause
    return CAUSE_OTHER


def _trial_merge(branch: str, base: str, repo: str):
    """解析兩端並試算三方合併 tree（只寫物件）。回傳 (old_head, branch_sha, tree, 中止說明, 是否良性)。

    良性＝「已合併」與「ref 解析失敗」：都不是文字衝突，預檢放行，由取得名額後的既有路徑判定。
    """
    ok, old_head = _resolve_commit(f"refs/heads/{base}", repo)
    ok2, branch_sha = _resolve_commit(f"refs/heads/{branch}", repo)
    if not (ok and ok2):
        return "", "", "", MergeMessages.CAS_REF_UNRESOLVED.format(base=base, branch=branch), True
    if _git_raw(["merge-base", "--is-ancestor", branch_sha, old_head], repo).returncode == 0:
        return "", "", "", MergeMessages.CAS_ALREADY_MERGED.format(base=base, branch=branch), True
    ok, tree = _compute_merge_tree(old_head, branch_sha, repo)
    if not ok:
        return "", "", "", tree, False
    return old_head, branch_sha, tree, "", False


def precheck_merge_conflict(branch: str, base: str, repo: str) -> str:
    """進場排隊前的預檢：空字串＝可進場（含已合併、空合併、ref 解析失敗），否則為文字衝突說明。"""
    _, _, _, why, benign = _trial_merge(branch, base, repo)
    return "" if benign else why


def _prepare_candidate(branch: str, base: str, repo: str, message: str):
    """計算待合併 commit（只寫物件）。回傳 (merge_commit, old_head, 中止說明)。"""
    old_head, branch_sha, tree, why, _ = _trial_merge(branch, base, repo)
    if why:
        return None, "", why
    _, old_tree = _git_out(["rev-parse", f"{old_head}^{{tree}}"], repo)
    if tree == old_tree:
        return None, "", MergeMessages.CAS_EMPTY_MERGE
    ok, commit = _git_out(["commit-tree", tree, "-p", old_head, "-p", branch_sha, "-m", message], repo)
    if not ok:
        return None, "", MergeMessages.CAS_COMMIT_TREE_FAILED.format(error=commit)
    return commit, old_head, ""


def _cas_attempt(branch: str, base: str, repo: str, check: Optional[PreMergeCheck], message: str, box: dict):
    """單次嘗試：算 commit → 合併前檢查 → update-ref CAS。回傳 (status, error)。"""
    box["attempt"] = box.get("attempt", 0) + 1
    reused = box.pop("free_pending", False)
    if not reused:  # 上一次失敗僅因豁免路徑推進者不計入 max_retries
        box["charged"] = box.get("charged", 0) + 1
    limit = box.get("max_retries")
    if limit is not None and box.get("charged", 0) > limit + 1:
        box["cause"] = CAUSE_CAS_EXHAUSTED
        return "abort", MergeMessages.CAS_RETRY_LIMIT.format(limit=limit, error=box.get("last_retry_error", ""))
    commit, old_head, why = _prepare_candidate(branch, base, repo, message)
    if commit is None:
        box["cause"] = _abort_cause(why)
        return "abort", why
    ref = f"refs/heads/{base}"
    # 前次已綠燈、且 main 自此只被豁免路徑推進：豁免改動不影響檢查結果，沿用不重跑（只重算 tree 與 update-ref）
    if not (reused and box.get("check_green")):
        box["check_green"] = False
        verdict = _run_pre_merge_check(check, commit, ref, old_head, box["attempt"])
        if verdict.kind != KIND_GREEN:
            box["kind"], box["cause"] = verdict.kind, verdict.cause
            return "abort", verdict.reason
        box["check_green"] = True
    proc = _git_raw(["update-ref", ref, commit, old_head], repo)
    if proc.returncode != 0:
        box["last_retry_error"] = proc.stderr.decode("utf-8", "replace").strip()
        if _moved_by_exempt_only(repo, ref, old_head, box.get("exempt")):
            box["free_pending"] = True
            return "retry_exempt", box["last_retry_error"]
        return "retry", box["last_retry_error"]
    box["commit"], box["old_head"] = commit, old_head
    box["guard_stderr"] = proc.stderr.decode("utf-8", "replace")
    return "done", ""


def _parse_raw_diff(raw: bytes) -> list:
    """解析 `diff-tree -r -z --raw --no-renames` 為 [(舊 mode, 新 mode, 舊 sha, 新 sha, 狀態, 路徑)]。"""
    tokens = raw.split(_NUL)
    entries = []
    for meta, path in zip(tokens[0::2], tokens[1::2]):
        f = meta.decode().lstrip(":").split(" ")
        entries.append((f[0], f[1], f[2], f[3], f[4][:1], path.decode("utf-8", "surrogateescape")))
    return entries


_UNREADABLE = ("?", "?")  # 目錄、讀不到或雜湊失敗：與任何版本都不相等
_SYMLINK_MODE = "120000"


def _needs_single_hash(path: str) -> bool:
    """hash-object --stdin-paths 以行分隔、去掉行尾 CR，並把雙引號開頭的行當成跳脫格式。"""
    return "\n" in path or "\r" in path or path.startswith('"')


def _hash_files(repo: str, paths: list) -> dict:
    """一般檔的 blob sha：{路徑: sha}。一次批次計算；批次失敗（例如其間有檔消失）改逐檔。"""
    batch = [path for path in paths if not _needs_single_hash(path)]
    table = {}
    if batch:
        data = b"".join(path.encode("utf-8", "surrogateescape") + b"\n" for path in batch)
        proc = _git_raw(["hash-object", "--stdin-paths"], repo, data)
        shas = proc.stdout.decode().split()
        if proc.returncode == 0 and len(shas) == len(batch):
            table = dict(zip(batch, shas))
    for path in paths:
        if path not in table:
            ok, sha = _git_out(["hash-object", "--", path], repo)
            table[path] = sha if ok else "?"
    return table


def _worktree_states(repo: str, paths: list) -> dict:
    """工作區各路徑的 (mode, sha)；不存在為 None。core.fileMode 為 false 時一般檔的 mode 為空字串（不比對）。"""
    ok, text = _git_out(["config", "--type=bool", "--get", "core.filemode"], repo)
    use_mode = not (ok and text == "false")
    states, regular = {}, {}
    for path in paths:
        full = os.path.join(repo, path)
        try:
            mode = os.lstat(full).st_mode
        except (FileNotFoundError, NotADirectoryError):
            states[path] = None
            continue
        if stat.S_ISLNK(mode):
            proc = _git_raw(["hash-object", "--stdin"], repo, os.fsencode(os.readlink(full)))
            states[path] = (_SYMLINK_MODE, proc.stdout.decode().strip()) if proc.returncode == 0 else _UNREADABLE
        elif stat.S_ISREG(mode):
            regular[path] = ("100755" if mode & stat.S_IXUSR else "100644") if use_mode else ""
        else:
            states[path] = _UNREADABLE
    shas = _hash_files(repo, list(regular))
    states.update({path: (mode, shas[path]) for path, mode in regular.items()})
    return states


def _is_version(state: Optional[tuple], mode: str, sha: str) -> bool:
    """index 或工作區的狀態是否等於 diff-tree 列出的該版本；全 0 的 sha 表示該版本沒有這個檔。"""
    if set(sha) == {_ZERO_SHA_CHAR}:
        return state is None
    if state is None or state[1] != sha:
        return False
    return state[0] == mode or (state[0] == "" and mode != _SYMLINK_MODE)


def _index_entries(repo: str) -> dict:
    """共用 index：路徑 -> (mode, sha)（stage 0）；有衝突 stage 的路徑為 None。"""
    proc = _git_raw(["ls-files", "-s", "-z"], repo)
    table = {}
    for rec in proc.stdout.split(_NUL):
        if not rec:
            continue
        meta, _, path = rec.decode("utf-8", "surrogateescape").partition("\t")
        mode, sha, stage = meta.split(" ")
        table[path] = (mode, sha) if stage == "0" else None
    return table


def _syncable(entry: tuple, index: dict, disk: dict, tried: bool) -> bool:
    """index 與工作區皆等於舊 HEAD 才可同步。

    tried：本行程上一次嘗試已選中此檔時，另接受做到一半的狀態（index 已是新版，工作區是舊版或新版）。
    """
    old_mode, new_mode, old_sha, new_sha, _, path = entry
    if path in index and index[path] is None:
        return False  # 有衝突 stage
    staged, on_disk = index.get(path), disk[path]
    if _is_version(staged, old_mode, old_sha) and _is_version(on_disk, old_mode, old_sha):
        return True
    return tried and _is_version(staged, new_mode, new_sha) and (
        _is_version(on_disk, old_mode, old_sha) or _is_version(on_disk, new_mode, new_sha))


def _blocked_by_parent(repo: str, path: str, removing: set) -> bool:
    """上層路徑有非目錄（檔案或連結）擋著：checkout-index -f 會刪掉它。同一次同步會先移除的檔不算。"""
    parent = os.path.dirname(path)
    while parent:
        full = os.path.join(repo, parent)
        if os.path.lexists(full) and parent not in removing and (os.path.islink(full) or not os.path.isdir(full)):
            return True
        parent = os.path.dirname(parent)
    return False


def _select_entries(repo: str, entries: list, tried: list) -> list:
    """比對後可同步的項目；同一次讀取 index 與批次雜湊，縮短比對到寫入的間隔。"""
    index, disk = _index_entries(repo), _worktree_states(repo, [e[5] for e in entries])
    chosen = [e for e in entries if _syncable(e, index, disk, e in tried)]
    removing = {e[5] for e in chosen if e[4] == "D"}
    return [e for e in chosen if e[4] == "D" or not _blocked_by_parent(repo, e[5], removing)]


def _apply_sync(repo: str, to_sync: list) -> tuple[str, str]:
    """把新 HEAD 的內容寫入共用 index 與工作區。回傳 (status, error)，供重試包裝。"""
    lines = []
    for _, new_mode, _, new_sha, status, path in to_sync:
        if status == "D":
            lines.append(f"0 {_ZERO_SHA_CHAR * _SHA_HEX_LEN}\t{path}")
        else:
            lines.append(f"{new_mode} {new_sha}\t{path}")
    payload = _NUL.join(line.encode("utf-8", "surrogateescape") for line in lines) + _NUL
    proc = _git_raw(["update-index", "-z", "--index-info"], repo, payload)
    if proc.returncode != 0:
        return "retry", proc.stderr.decode("utf-8", "replace").strip()
    for path in (e[5] for e in to_sync if e[4] == "D"):
        if os.path.lexists(os.path.join(repo, path)):
            os.remove(os.path.join(repo, path))
    present = [e[5] for e in to_sync if e[4] != "D"]
    if present:
        data = _NUL.join(p.encode("utf-8", "surrogateescape") for p in present) + _NUL
        proc = _git_raw(["checkout-index", "-f", "-z", "--stdin"], repo, data)
        if proc.returncode != 0:
            return "retry", proc.stderr.decode("utf-8", "replace").strip()
    return "done", ""


@dataclass
class _Segment:
    """一次 ref 推進與它的同步進度；中斷後以同一個物件補做，才認得做到一半的檔。"""

    old: str
    new: str
    entries: Optional[list] = None  # None 表示還沒取得改動清單
    tried: list = field(default_factory=list)  # 最近一次嘗試選中的項目

    def failed_files(self) -> str:
        """同步沒完成時要還原的檔，供貼進命令。"""
        names = [e[5] for e in self.tried or self.entries or []]
        if names:
            return " ".join(shlex.quote(name) for name in names)
        return MergeMessages.CAS_SYNC_FILES_UNKNOWN.format(old=self.old, new=self.new)


def _sync_shared_checkout(repo: str, base: str, old_head: str, new_head: str,
                          segment: Optional[_Segment] = None) -> tuple[list, list]:
    """只同步「index 與工作區皆等於舊 HEAD」的檔；其餘列為 skipped 不動。回傳 (synced, skipped)。"""
    segment = segment or _Segment(old_head, new_head)
    ok, current = _git_out(["symbolic-ref", "-q", "--short", "HEAD"], repo)
    if not ok or current != base:
        segment.entries = []
        return [], []  # 共用 checkout 不在 base 分支：其 index 與本次 ref 推進無關
    raw = _git_raw(["diff-tree", "-r", "-z", "--raw", "--no-renames", old_head, new_head], repo).stdout
    entries = segment.entries = _parse_raw_diff(raw)

    def attempt() -> tuple[str, str]:
        """每次嘗試都重新比對：退避期間他人可能暫存或改寫同檔，不可沿用上一次的判定。"""
        segment.tried = _select_entries(repo, entries, segment.tried)
        return _apply_sync(repo, segment.tried) if segment.tried else ("done", "")

    status, error, _ = _run_with_retry(attempt)
    if status != "done":
        _emit_cas_line(repo, MergeMessages.CAS_SYNC_FAILED_GUIDE.format(files=segment.failed_files(), error=error))
        return [], [e[5] for e in entries] + [MergeMessages.CAS_SYNC_FAILED.format(error=error)]
    return [e[5] for e in segment.tried], [e[5] for e in entries if e not in segment.tried]


_SYNC_ERRORS = (OSError, subprocess.SubprocessError, ValueError)


def _sync_after_write(repo: str, base: str, segment: _Segment) -> tuple[list, list, list]:
    """寫入 ref 之後同步並立即三平面核對，回傳 (synced, skipped, mismatched)。

    例外只警告不往外拋：ref 已寫入，不得改變合併結果或中斷同批後續成員。
    """
    try:
        synced, skipped = _sync_shared_checkout(repo, base, segment.old, segment.new, segment)
    except _SYNC_ERRORS as exc:
        _emit_cas_line(repo, MergeMessages.CAS_SYNC_FAILED_GUIDE.format(files=segment.failed_files(), error=exc))
        return [], [e[5] for e in segment.entries or []] + [MergeMessages.CAS_SYNC_FAILED.format(error=exc)], []
    try:
        return synced, skipped, _verify_three_planes(repo, synced, segment.new)
    except _SYNC_ERRORS as exc:
        _emit_cas_line(repo, MergeMessages.CAS_VERIFY_FAILED.format(count=len(synced), error=exc))
        return synced, skipped, []


def _sync_single(repo: str, base: str, segment: _Segment) -> tuple[list, list, list]:
    """單票路徑：同步途中被中斷時補做一次再往外拋。

    此時已離開呼叫端的 hold（或從未進入），SIGTERM 轉 KeyboardInterrupt 須在這裡自己提供。
    """
    with _sigterm_as_interrupt():
        try:
            return _sync_after_write(repo, base, segment)
        except KeyboardInterrupt:
            _sync_after_write(repo, base, segment)
            raise


# 閘門續測期間從主 checkout 載入的檔：包裝腳本、它與閘門共用的 lib、閘門自己延後匯入的模組。
# 拆批後先寫入的段含這些檔時，立即同步會讓包裝腳本載入新版而持有名額的本行程仍是舊版，故延到整批結束。
GATE_RUNTIME_PATHS = (".claude/scripts/run-with-timeout.py", ".claude/lib/", ".claude/skills/worktree/scripts/")
GATE_RUNTIME_EXCLUDED = (".claude/lib/tests/",)  # 只有測試會載入


def _touches_gate_runtime(repo: str, old_head: str, new_head: str) -> bool:
    """該段是否改到 GATE_RUNTIME_PATHS；查不到（含逾時）時視為有，延後同步。"""
    try:
        proc = _git_raw(["diff-tree", "-r", "--name-only", "-z", "--no-renames", old_head, new_head], repo)
    except (OSError, subprocess.SubprocessError) as exc:
        _emit_cas_line(repo, f"[WARNING] 查不到本段的改動清單，延到整批結束才同步：{exc}")
        return True
    paths = [raw.decode("utf-8", "surrogateescape") for raw in proc.stdout.split(_NUL) if raw]
    return proc.returncode != 0 or any(
        path.startswith(GATE_RUNTIME_PATHS) and not path.startswith(GATE_RUNTIME_EXCLUDED) for path in paths)


def _verify_three_planes(repo: str, synced: list, new_head: str) -> list:
    """三平面核對：同步過的檔中 index 與 new_head 不一致者。須在同步後立即呼叫，之後他人的編輯不算。"""
    if not synced:
        return []
    proc = _git_raw(["ls-tree", "-r", "-z", new_head], repo)
    if proc.returncode != 0:
        raise ValueError(proc.stderr.decode("utf-8", "replace").strip())
    head = {}
    for rec in proc.stdout.split(_NUL):
        meta, _, path = rec.decode("utf-8", "surrogateescape").partition("\t")
        if path:
            mode, _, sha = meta.split(" ")
            head[path] = (mode, sha)
    index = _index_entries(repo)
    return [path for path in synced if index.get(path) != head.get(path)]


def split_mismatched(mismatched: list, own_files: Optional[list]) -> tuple[list, list]:
    """把核對不一致的檔分成 (本批不一致, 他線暫態)。

    own_files 為本批（呼叫端自己的分支）的檔；None 時全部視為本批。不在 own_files 內者屬批次他方的檔。
    """
    own = None if own_files is None else set(own_files)
    bad = [path for path in mismatched if own is None or path in own]
    return bad, [path for path in mismatched if path not in bad]


def _own_files(repo: str, merge_commit: str) -> Optional[list]:
    """合併 commit 相對第一親代帶入的檔 = 該分支自己的檔；失敗回 None（呼叫端視為全部本批）。"""
    try:
        ok, out = _git_out(["diff-tree", "-r", "--name-only", "--no-renames", f"{merge_commit}^1", merge_commit], repo)
    except (OSError, subprocess.SubprocessError) as exc:  # 合併已寫入，不得因分組資訊取不到而回報失敗
        _emit_cas_line(repo, f"[WARNING] 查不到本批自己的檔，三平面核對全部視為本批：{exc}")
        return None
    return out.splitlines() if ok else None


BATCH_RETRY_LIMIT = "CAS 重試超過上限 {limit} 次，批次已中止；最後一次失敗原因：{error}"
BATCH_REF_UNRESOLVED = "批次合併無法解析 {ref}"
BATCH_LEADER_FAILED = "批次合併例外，領導者與跟隨者各自退回單跑：{error}"


class _BatchRun:
    """批次合併：在 base 上為每張建一個 merge commit 成鏈（各用自己的訊息），先測後寫。

    鏈尾綠燈即單次 CAS 推到鏈尾；紅燈時對前綴對半測試：綠燈前綴先寫入，單一分支仍紅者拒絕，
    其餘以新的 ref 重建鏈繼續。沒有「先寫後測」路徑。units[0] 為領導者（呼叫端自己的票）。
    """

    def __init__(self, units: list, repo: str, base: str, check: Optional[PreMergeCheck],
                 hooks: BatchHooks, max_retries: Optional[int], exempt: Optional[ExemptPredicate] = None):
        self.exempt = exempt
        self.charged = 0
        self.free_pending = False
        self.moved_by_exempt = False
        self.reuse_green = False
        self.green_units: list = []  # 整鏈綠燈時的成員（依序）；僅豁免推進且成員與順序相同的重試可沿用
        self.pending = list(units)
        self.leader = units[0]
        self.repo, self.ref, self.check, self.hooks = repo, f"refs/heads/{base}", check, hooks
        self.max_retries = max_retries
        self.written: dict = {}
        self.leader_verdict: Optional[SuiteVerdict] = None  # 領導者自己未寫入的原因
        self.last_error = ""
        self.box: dict = {}  # 重試預算用盡時的中止原因
        self.guard_stderr = ""  # 各次成功寫入的 hook stderr，依序串接
        self.base = base
        self.synced: list = []  # 各段同步結果；外部 commit 落在段與段之間，不併入同步範圍
        self.skipped: list = []
        self.mismatched: list = []
        self.unsynced: list = []  # 已寫入而未同步完的 _Segment，依寫入順序；做完才移除
        self.tip = ""
        self.attempts = 0

    def attempt(self) -> tuple:
        self.attempts += 1
        self.reuse_green = self.free_pending  # 上一次失敗僅因豁免路徑推進：沿用整鏈綠燈，不重跑檢查
        if not self.free_pending:  # 上一次失敗僅因豁免路徑推進者不計入 max_retries
            self.charged += 1
            self.green_units = []
        self.free_pending = False
        if self.max_retries is not None and self.charged > self.max_retries + 1:
            self.box["cause"] = CAUSE_CAS_EXHAUSTED
            return "abort", BATCH_RETRY_LIMIT.format(limit=self.max_retries, error=self.last_error)
        while self.pending:
            self.moved_by_exempt = False
            status = self._round()
            if status == "retry" and self.moved_by_exempt:
                self.free_pending = True
                return "retry_exempt", self.last_error
            if status != "next":
                return status, self.last_error
        return "done", ""

    def release_pending(self) -> None:
        """批次結束仍未處理的跟隨者退回單跑（認領撤除）。"""
        for unit in self.pending:
            if unit is not self.leader:
                self.hooks.on_dropped(unit)
        self.pending = []

    def _sync_segment(self, segment: _Segment) -> None:
        """寫入一段後立即同步；該段含閘門執行期會載入的檔時延後，其後各段一併延後以維持順序。"""
        waiting = bool(self.unsynced)
        self.unsynced.append(segment)
        if not waiting and not _touches_gate_runtime(self.repo, segment.old, segment.new):
            self.sync_all()

    def sync_all(self) -> None:
        """同步全部待同步的段；中途被中斷時該段留在清單，再次呼叫即補做。"""
        while self.unsynced:
            synced, skipped, mismatched = _sync_after_write(self.repo, self.base, self.unsynced[0])
            self.unsynced.pop(0)
            self.synced += synced
            self.skipped += skipped
            self.mismatched += mismatched

    def _round(self) -> str:
        ok, head = _resolve_commit(self.ref, self.repo)
        if not ok:
            self.last_error = BATCH_REF_UNRESOLVED.format(ref=self.ref)
            return "abort"
        self._prune_dead()
        chain = self._build(head)
        if chain is None:
            return "abort"
        if not chain:
            self.pending = []
            return "next"
        return self._settle([u for u, _ in chain], [head] + [c for _, c in chain])

    def _prune_dead(self) -> None:
        alive = []
        for unit in self.pending:
            if unit is self.leader or self.hooks.alive(unit):
                alive.append(unit)
            else:
                self.hooks.on_dropped(unit)
        self.pending = alive

    def _link(self, cur: str, unit: BatchItem) -> tuple:
        """以 cur 為親代併入 unit；回 (True, merge commit) 或 (False, 說明)。"""
        if _git_raw(["merge-base", "--is-ancestor", unit.branch_sha, cur], self.repo).returncode == 0:
            return False, MergeMessages.CAS_ALREADY_MERGED.format(base=self.ref, branch=unit.branch)
        ok, tree = _compute_merge_tree(cur, unit.branch_sha, self.repo)
        if not ok:
            return False, tree
        _, cur_tree = _git_out(["rev-parse", f"{cur}^{{tree}}"], self.repo)
        if tree == cur_tree:
            return False, MergeMessages.CAS_EMPTY_MERGE
        ok, commit = _git_out(["commit-tree", tree, "-p", cur, "-p", unit.branch_sha, "-m", unit.message], self.repo)
        return (True, commit) if ok else (False, MergeMessages.CAS_COMMIT_TREE_FAILED.format(error=commit))

    def _build(self, head: str) -> Optional[list]:
        """依序成鏈；跟隨者衝突或空合併者剔除退回單跑。領導者失敗回 None（跟隨者全數退回）。"""
        cur, chain = head, []
        for unit in self.pending:
            ok, commit = self._link(cur, unit)
            if ok:
                chain.append((unit, commit))
                cur = commit
            elif unit is self.leader:
                self.leader_verdict = SuiteVerdict(KIND_ABORTED, commit, _abort_cause(commit))
                self.last_error = commit
                self.release_pending()
                return None
            else:
                self.hooks.on_dropped(unit)
        self.pending = [u for u, _ in chain]
        return chain

    def _check(self, commits: list, idx: int, lo: int) -> SuiteVerdict:
        return _run_pre_merge_check(self.check, commits[idx], self.ref, commits[lo], self.attempts)

    def _settle(self, units: list, commits: list) -> str:
        """測鏈尾；紅燈則前綴對半，回 next／retry。"""
        lo, hi = 0, len(units)
        if self.reuse_green and units == self.green_units:  # 有成員離場即是沒測過的組合，須重新檢查
            return self._write(units, commits, lo, hi)
        red = self._check(commits, hi, lo)
        if red.kind == KIND_GREEN:
            self.green_units = list(units)
            return self._write(units, commits, lo, hi)
        if has_no_result(red.kind):
            return self._abandon(units, lo, red)
        while True:
            if hi == lo + 1:
                return self._reject(units, hi, red)
            mid = (lo + hi) // 2
            verdict = self._check(commits, mid, lo)
            if has_no_result(verdict.kind):  # 已寫入的綠燈前綴保留，其餘成員沒有結果
                return self._abandon(units, lo, verdict)
            if verdict.kind != KIND_GREEN:
                hi, red = mid, verdict
                continue
            status = self._write(units, commits, lo, mid)
            if status != "ok":
                return status
            lo = mid

    def _abandon(self, units: list, lo: int, verdict: SuiteVerdict) -> str:
        """未判定、測試未執行或環境錯誤：units[lo:] 都沒有結果，不對半、不重跑；領導者記理由，跟隨者以裁決檔回報同一理由。"""
        for unit in units[lo:]:
            if unit is self.leader:
                self.leader_verdict = verdict
            else:
                self.hooks.on_refused(unit, verdict)
        self.pending = []
        return "next"

    def _reject(self, units: list, hi: int, verdict: SuiteVerdict) -> str:
        unit = units[hi - 1]
        if unit is self.leader:
            self.leader_verdict = verdict
        else:
            self.hooks.on_refused(unit, verdict)
        self.pending = units[hi:]
        return "next"

    def _seize(self, followers: list) -> tuple:
        """寫入前逐個搶下跟隨者的認領；回 (搶到的, 已被撤回的)。"""
        seized, lost = [], []
        for unit in followers:
            (seized if self.hooks.seize(unit) else lost).append(unit)
        return seized, lost

    def _write(self, units: list, commits: list, lo: int, hi: int) -> str:
        """綠燈前綴 units[lo:hi] 單次 CAS 寫入；回 ok（續測）、next（有人離場，重建）、retry（CAS 失敗）。"""
        dead = [u for u in units[lo:hi] if u is not self.leader and not self.hooks.alive(u)]
        if dead:
            for unit in dead:
                self.hooks.on_dropped(unit)
            self.pending = [u for u in units[lo:] if all(u is not d for d in dead)]
            return "next"
        seized, lost = self._seize([u for u in units[lo:hi] if u is not self.leader])
        if lost:  # 跟隨者已先撤回認領：不寫入它，其餘重建
            for unit in seized:
                self.hooks.restore(unit)
            for unit in lost:
                self.hooks.on_dropped(unit)
            self.pending = [u for u in units[lo:] if all(u is not d for d in lost)]
            return "next"
        try:
            proc = _git_raw(["update-ref", self.ref, commits[hi], commits[lo]], self.repo)
        finally:
            for unit in seized:  # 寫入完成或失敗都歸還認領，跟隨者以祖先判定回報
                self.hooks.restore(unit)
        if proc.returncode != 0:
            self.last_error = proc.stderr.decode("utf-8", "replace").strip()
            self.moved_by_exempt = _moved_by_exempt_only(self.repo, self.ref, commits[lo], self.exempt)
            self.pending = units[lo:]
            return "retry"
        self.tip = commits[hi]
        for offset, unit in enumerate(units[lo:hi]):  # 先記已寫入再同步：同步的任何問題都不得使它被當成未寫入
            self.written[unit.branch] = commits[lo + 1 + offset]
        self.guard_stderr += proc.stderr.decode("utf-8", "replace")
        self._sync_segment(_Segment(commits[lo], commits[hi]))
        self.pending = units[hi:]
        if not self.pending:
            return "next"
        return "ok"


def _merge_batch(leader: BatchItem, followers: list, repo: str, base: str,
                 check: Optional[PreMergeCheck], hooks: BatchHooks, max_retries: Optional[int],
                 exempt: Optional[ExemptPredicate] = None) -> Optional[MergeOutcome]:
    """領導者批次合併；批次機制拋例外且尚未寫入時回 None，由呼叫端退回單票路徑。"""
    run = _BatchRun([leader] + followers, repo, base, check, hooks, max_retries, exempt)
    try:
        status, error, attempts = _run_with_retry(run.attempt, repo, run.box)
    except Exception as exc:  # 批次機制故障：未寫入則全部退回單跑，已寫入則如實回報
        sys.stderr.write(f"[WARNING] merge-gate 批次例外：{exc}\n")
        run.leader_verdict = SuiteVerdict(KIND_ABORTED, BATCH_LEADER_FAILED.format(error=exc))
        status, error, attempts = "abort", run.leader_verdict.reason, run.attempts
        if not run.written:
            run.release_pending()
            return None
    finally:  # 含中斷：已寫入而沒有同步完的段在離開前補上
        run.sync_all()
    run.release_pending()
    synced, skipped = run.synced, run.skipped
    if leader.branch in run.written:
        commit = run.written[leader.branch]
        return MergeOutcome(True, "", commit, synced, skipped, attempts, own_files=_own_files(repo, commit),
                            mismatched=run.mismatched, guard_stderr=run.guard_stderr)
    verdict = run.leader_verdict or SuiteVerdict(KIND_ABORTED, error or MergeMessages.CAS_CHECK_FAILED,
                                                 run.box.get("cause", CAUSE_OTHER))
    return MergeOutcome(False, verdict.reason, "", synced, skipped, attempts, kind=verdict.kind,
                        cause=verdict.cause)


def merge_branch_cas(
    branch: str,
    repo: Optional[str] = None,
    base: str = DEFAULT_BASE_BRANCH,
    pre_merge_check: Optional[PreMergeCheck] = None,
    message: Optional[str] = None,
    max_retries: Optional[int] = None,
    hold: "Optional[ContextManager]" = None,
    batch: Optional[BatchHooks] = None,
    exempt_paths: Optional[ExemptPredicate] = None,
) -> MergeOutcome:
    """以 CAS 把 branch 合併進 base（--no-ff 等價：雙親代 commit）。合併主流程的唯一入口。

    pre_merge_check：預設 None（直接 update-ref）。簽名
    `(merge_commit_sha, target_ref, expected_old_sha, attempt) -> CheckResult`，
    在 commit-tree 之後、update-ref 之前呼叫。回傳 passed=False 或拋例外時不執行
    update-ref，ref 不變，理由放進 MergeOutcome.error 並印出。
    CAS 重試時每次嘗試依新 HEAD 產生不同 commit，因此每次嘗試都重新呼叫檢查
    （檢查成本隨重試次數倍增；是否快取或縮短由檢查端決定）。
    max_retries：預設 None（沿用 _run_with_retry 的預算）；給定時 CAS 重試超過該次數即中止，
    回報最後一次失敗原因，ref 不變、分支保留。
    hold：預設 None。給定時為 context manager，在第一次產生合併 commit 之前進入、所有嘗試
    （含 CAS 重試）結束後離開，涵蓋 update-ref 完成與各種中止路徑；合併閘門用它整段持有
    heavy 名額，使檢查窗口不含排隊時間。
    exempt_paths：預設 None。給定時為路徑豁免判定 `(path) -> bool`；CAS 因 main 被推進而失敗、
    且 expected_old..新 head 的改動全在豁免路徑時，該次重試不計入 max_retries 與退避預算，
    改受 _EXEMPT_RETRY_MAX／_EXEMPT_WALL_CAP_SECONDS 獨立上限；任何非豁免路徑改動維持原預算。
    成功後共用 index/工作區只同步未被他人動過的檔。
    """
    if repo is None:
        from lib.git_utils import get_project_root  # 延後匯入：scripts 載入時 .claude 尚未進 sys.path

        repo = get_project_root()
    msg = message or f"Merge branch '{branch}'"
    box: dict = {"max_retries": max_retries, "exempt": exempt_paths}
    with (hold if hold is not None else contextlib.nullcontext()):
        if batch is not None:
            followed = batch.followed()
            if followed is not None:
                return followed
            followers = batch.collect()
            ok, sha = _resolve_commit(f"refs/heads/{branch}", repo)
            if followers and ok:
                outcome = _merge_batch(BatchItem(branch, sha, msg), followers, repo, base,
                                       pre_merge_check, batch, max_retries, exempt_paths)
                if outcome is not None:
                    return outcome
            elif followers:  # 領導者分支無法解析：不批次，認領撤除
                for unit in followers:
                    batch.on_dropped(unit)
        status, error, attempts = _run_with_retry(
            lambda: _cas_attempt(branch, base, repo, pre_merge_check, msg, box), repo, box
        )
    if status != "done":
        return MergeOutcome(ok=False, error=error, attempts=attempts, kind=box.get("kind", KIND_ABORTED),
                            cause=box.get("cause", CAUSE_OTHER))
    synced, skipped, mismatched = _sync_single(repo, base, _Segment(box["old_head"], box["commit"]))
    return MergeOutcome(True, "", box["commit"], synced, skipped, attempts, own_files=_own_files(repo, box["commit"]),
                        mismatched=mismatched, guard_stderr=box["guard_stderr"])

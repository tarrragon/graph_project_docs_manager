#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml"]
# ///
"""
Blog Issue Write Guard Hook

Purpose: 公開 blog issue（tarrragon/blog）送出後收不回，內容檢查只在
teaching-sync 的 submit／correct 腳本內；本守衛攔下不經腳本的直接寫入。

Trigger: PreToolUse（Bash 經分派器；GitHub MCP 的 issue 寫入工具直接註冊）

決定:
  - deny: 開新 issue（指向 submit）
  - deny: 任何 issue 寫入，但 repo 看不出來（值在變數或命令替換裡、目錄判不出）；
          同一命令內的字面賦值會先代入
  - ask : 留言、編輯、關閉、label 寫入、其他 gh api 寫入、graphql mutation、graphql 查詢看不到內容（放在檔案、命令替換或變數）、
          無法解析但含 gh 與 tarrragon/blog 的命令
  - 放行時不輸出決定
  - session 自己的專案（CLAUDE_PROJECT_DIR 的 origin）為 tarrragon/blog 時，
    上列 deny／ask 都改為不輸出決定；無法判定視為不是 blog 專案

例外語意: run_hook_safely 預設（不阻擋，寫 stderr 與日誌）。框架的 lib 沒有本檔要匯入的
名稱時（只更新本 skill 而框架仍是舊版），可能寫入 blog 的呼叫以結束碼 2 擋下，其餘以 1 結束。
射程外的路徑見 teaching-sync SKILL.md。
"""

import json
import logging
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

_CLAUDE_DIR = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_CLAUDE_DIR))

IMPORT_FAILURE = None
try:
    from lib import setup_hook_logging, run_hook_safely
    from lib.hook_io import (
        BLOCK_REASON_FALLBACK,
        build_text_or_fallback,
        create_pretooluse_output,
        read_json_from_stdin,
        write_hook_output,
    )
    # skip_wrappers／nested_script：與 git 呼叫定位共用同一套包裝命令與巢狀 shell 判讀
    from lib.git_command_parse import (
        nested_script,
        skip_wrappers,
        parse_command_statements_with_dirs,
        strip_heredoc_bodies,
        strip_line_comments,
    )
    from lib.command_target import command_targets
    from lib.shell_literal_env import expand_known, literal_assignments
    from lib.test_command_parse import read_substitution
except ImportError as exc:  # skill 比框架新（只更新 skill 的專案）：由 main_without_lib 寫 stderr 並判定
    IMPORT_FAILURE = exc

HOOK_NAME = "blog-issue-write-guard"
BLOG_REPO = "tarrragon/blog"
DENY, ASK = "deny", "ask"
UNDECIDED = "undecided"  # 看得到寫入而看不出 repo；輸出 deny，理由另寫
MAX_NESTING = 5
REMOTE_TIMEOUT_SEC = 3

ISSUE_CREATE = {"create", "new"}
ISSUE_WRITE = {"comment", "edit", "close", "reopen", "delete", "transfer",
               "lock", "unlock", "pin", "unpin", "develop"}
LABEL_WRITE = {"create", "edit", "delete", "clone"}
# 不帶值的旗標；issue 子命令的其他旗標一律視為吃掉下一個 token
ISSUE_BOOL_FLAGS = {"-w", "--web", "-e", "--editor", "--yes", "--edit-last", "--delete-last",
                    "--create-if-none", "--remove-milestone", "--list", "--checkout", "--force"}
API_VALUE_FLAGS = {"-X", "--method", "-f", "--raw-field", "-F", "--field", "-H", "--header",
                   "--input", "-q", "--jq", "-t", "--template", "--hostname", "-p",
                   "--preview", "--cache"}
API_BODY_FLAGS = {"-f", "--raw-field", "-F", "--field", "--input"}

MCP_PREFIX = "mcp__github__"
MCP_WRITE_TOOLS = {"issue_write", "add_issue_comment", "update_issue_comment",
                   "sub_issue_write", "update_issue_status", "assign_copilot_to_issue"}

_UNKNOWN_VALUE_RE = re.compile(r"[$`]")
_NESTED_SHELL_RE = re.compile(r"(?<![\w-])(?:(?:ba|z|da)?sh\s+-\w*c|eval)(?![\w-])")
# 查詢內容看不到：放在檔案，或整個由命令替換、反引號、變數帶入（查詢內的 $owner 不算）
_QUERY_UNSEEN_RE = re.compile(
    r"(?:(?:-[fF]|--(?:raw-)?field)=?)?query=(?:@|\$(?:\{?\w+\}?)?$|.*(?:\$\(|`))", re.DOTALL)
_ISSUE_URL_RE = re.compile(r"^https?://github\.com/([^/]+/[^/]+)/(?:issues|pull)/\d+")
_REPO_PREFIX_RE = re.compile(
    r"^(?:(?:https?|ssh)://(?:[^@/]+@)?github\.com/|git@github\.com:|github\.com/)")

DENY_REASON = (
    "[blog-issue-write-guard] 已擋下：直接對公開 repo tarrragon/blog 開 issue 會跳過內容檢查，"
    "送出後收不回。改用 teaching-sync 的 submit：\n"
    "  python3 .claude/skills/teaching-sync/scripts/submit_material.py <材料檔> --dry-run\n"
    "  取得用戶同意後：python3 .claude/skills/teaching-sync/scripts/submit_material.py "
    "<材料檔> --source-ticket <來源票 ID>\n"
    "材料格式見 .claude/skills/teaching-sync/SKILL.md〈submit〉。"
)
UNDECIDED_REASON = (
    "[blog-issue-write-guard] 已擋下：這個操作會寫入 GitHub issue，但看不出寫到哪個 repo"
    "（repo、issue 或目錄由變數、命令替換或不存在的目錄決定），無法排除公開 repo tarrragon/blog，"
    "送出後收不回。改法：以字面寫出 -R <owner>/<repo>（gh api 寫 repos/<owner>/<repo>/…），"
    "或在同一命令的開頭以 R=<owner>/<repo> 賦值，不加 export；命令含 read 或 eval 時賦值不採用，直接寫字面 -R。"
    "要寫到 tarrragon/blog 時改用 teaching-sync 的 submit 或 correct。"
)
ASK_REASON = (
    "[blog-issue-write-guard] 這個操作可能寫入公開 repo tarrragon/blog，內容會公開且收不回。"
    "請確認內容不含專案細節。回覆 blog 端更正留言可改用 "
    ".claude/skills/teaching-sync/scripts/correction.py reply（附機械掃描）。"
)


def normalize_repo(value: str) -> str:
    """repo 字串（URL／SSH／HOST/OWNER/REPO）收斂為小寫 owner/repo。"""
    repo = _REPO_PREFIX_RE.sub("", value.strip().lower()).rstrip("/")
    return repo[:-len(".git")] if repo.endswith(".git") else repo


def is_blog(repo) -> bool:
    return bool(repo) and normalize_repo(repo) == BLOG_REPO


def remote_repo(directory, logger):
    """該目錄 origin remote 的 URL；目錄未知或讀不到回 None。"""
    if not directory:
        return None
    # GIT_DIR 等變數會蓋過 -C，使讀到的不是該目錄的 repo
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        proc = subprocess.run(["git", "-C", directory, "remote", "get-url", "origin"],
                              capture_output=True, text=True, timeout=REMOTE_TIMEOUT_SEC, env=env)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        logger.info("讀取 origin remote 失敗 dir={}: {}".format(directory, exc))
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def split_repo_flag(args: list) -> tuple:
    """取出 -R／--repo 的值（含 `--repo=` 與黏寫），回傳 (值或 None, 其餘引數)。"""
    repo, rest, i = None, [], 0
    while i < len(args):
        tok = args[i]
        if tok in ("-R", "--repo") and i + 1 < len(args):
            repo, i = args[i + 1], i + 2
            continue
        if tok.startswith("--repo="):
            repo = tok[len("--repo="):]
        elif tok.startswith("-R") and len(tok) > 2:
            repo = tok[2:].lstrip("=")
        else:
            rest.append(tok)
        i += 1
    return repo, rest


def positionals(args: list) -> list:
    """略過旗標與旗標值後的位置引數；旗標值（如 --body 的內文）不參與判定。"""
    found, i = [], 0
    while i < len(args):
        tok = args[i]
        if tok.startswith("-") and len(tok) > 1:
            i += 1 if "=" in tok or tok in ISSUE_BOOL_FLAGS else 2
            continue
        found.append(tok)
        i += 1
    return found


def judge_repo(repo, directory, logger, decision):
    """寫入 repo 時的決定；repo 為 None 時取 directory 的 origin。"""
    if repo is None:
        if directory is None:
            return UNDECIDED
        repo = remote_repo(directory, logger)
    if repo and _UNKNOWN_VALUE_RE.search(repo):
        return UNDECIDED
    return decision if is_blog(repo) else None


def judge_issue_or_label(args: list, repo_flag, env_repo, directory, logger):
    """`gh issue …`／`gh label …`（args 已去掉 -R／--repo）。"""
    words = positionals(args)
    if len(words) < 2:
        return None
    group, action, targets = words[0], words[1], words[2:]
    if group == "issue" and action in ISSUE_CREATE:
        decision = DENY
    elif (group == "issue" and action in ISSUE_WRITE) or (group == "label" and action in LABEL_WRITE):
        decision = ASK
    else:
        return None

    if action == "transfer" and any(is_blog(t) for t in targets[1:]):
        return ASK  # 轉入 blog：目的地是位置引數
    if action == "transfer" and any(_UNKNOWN_VALUE_RE.search(t) for t in targets[1:]):
        return UNDECIDED
    url = _ISSUE_URL_RE.match(targets[0]) if targets else None
    repo = repo_flag or (url.group(1) if url else None) or env_repo or None
    if repo is None and targets and _UNKNOWN_VALUE_RE.search(targets[0]):
        return UNDECIDED  # 變數可能是 issue 的 URL，URL 會決定 repo
    return judge_repo(repo, directory, logger, decision)


def _parse_api_args(args: list) -> tuple:
    """回傳 (endpoint, method)；沒指定 method 而帶欄位或 --input 時視為 POST。"""
    endpoint, method, has_body, i = None, None, False, 0
    while i < len(args):
        tok = args[i]
        flag, value = tok, None
        if tok.startswith("--") and "=" in tok:
            flag, value = tok.split("=", 1)
        elif tok[:2] in ("-X", "-f", "-F") and len(tok) > 2:
            flag, value = tok[:2], tok[2:].lstrip("=")
        if flag in API_VALUE_FLAGS:
            if value is None:
                value = args[i + 1] if i + 1 < len(args) else ""
                i += 1
            if flag in ("-X", "--method"):
                method = value.upper()
            has_body = has_body or flag in API_BODY_FLAGS
        elif not tok.startswith("-") and endpoint is None:
            endpoint = tok
        i += 1
    return endpoint, method or ("POST" if has_body else "GET")


def judge_api(args: list, env_repo, directory, logger):
    """`gh api …`（args 為 api 之後的引數）。"""
    endpoint, method = _parse_api_args(args)
    if endpoint is None:
        return None
    path = re.sub(r"^https?://api\.github\.com", "", endpoint).split("?", 1)[0].strip("/")
    if path == "graphql":
        unseen = any(_QUERY_UNSEEN_RE.match(a) or a.split("=", 1)[0] == "--input" for a in args)
        return ASK if unseen or any("mutation" in a for a in args) else None
    if method in ("GET", "HEAD"):
        return None
    if "{owner}" in path or "{repo}" in path:
        if not env_repo and directory is None:
            return UNDECIDED
        current = normalize_repo(env_repo or remote_repo(directory, logger) or "")
        owner, _, name = current.partition("/")
        path = path.replace("{owner}", owner).replace("{repo}", name)
    parts = path.lower().split("/")
    if _UNKNOWN_VALUE_RE.search("/".join(parts[:3])):
        return UNDECIDED
    if len(parts) < 3 or parts[0] != "repos" or not is_blog("/".join(parts[1:3])):
        return None
    return DENY if parts[3:] == ["issues"] else ASK


def judge_statement(statement: list, directory, logger, depth: int):
    idx = skip_wrappers(statement)
    if idx is None or idx >= len(statement):
        return None
    script = nested_script(statement, idx)
    if script is not None:
        return judge_command(script, directory, logger, depth + 1)
    if os.path.basename(statement[idx]) != "gh":
        return None

    env_repo = os.environ.get("GH_REPO")
    for token in statement[:idx]:
        if token.startswith("GH_REPO="):
            env_repo = token[len("GH_REPO="):]

    repo_flag, args = split_repo_flag(statement[idx + 1:])
    if args[:1] == ["api"]:
        return judge_api(args[1:], env_repo, directory, logger)
    return judge_issue_or_label(args, repo_flag, env_repo, directory, logger)


def strictest(decisions: list):
    if DENY in decisions:
        return DENY
    return ASK if ASK in decisions else None


def _unparseable_decision(command: str):
    """無法解析時：命令含 gh 與 tarrragon/blog 才要求確認。"""
    if re.search(r"(?<![\w-])gh(?![\w-])", command) and BLOG_REPO in command.lower():
        return ASK
    return None


def quoted_substitutions(command: str) -> list:
    """雙引號內 `$(...)` 的本體：shell 會執行它，但語句切分把整段引號視為一個引數。"""
    text = strip_line_comments(strip_heredoc_bodies(command))
    bodies, quote, i = [], "", 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and quote != "'":
            i += 2
            continue
        if quote == '"' and text.startswith("$(", i):
            body, i = read_substitution(text, i + 2)
            bodies.append(body)
            continue
        if ch == quote:
            quote = ""
        elif not quote and ch in "'\"":
            quote = ch
        i += 1
    return bodies


def judge_command(command: str, cwd, logger, depth: int = 0):
    if depth >= MAX_NESTING:
        return _unparseable_decision(command)
    statements = parse_command_statements_with_dirs(command, cwd)
    if statements is None:
        return _unparseable_decision(command)
    decisions = [judge_statement(statement, directory, logger, depth)
                 for statement, directory, _unknown in statements]
    # 引號內替換的目錄以 payload cwd 計（不追蹤其前的 cd）
    decisions += [judge_command(body, cwd, logger, depth + 1)
                  for body in quoted_substitutions(command)]
    return strictest(decisions)


def judge_undecided(command: str, cwd, logger, depth: int = 0):
    """代入同命令的字面賦值後重判一次：補上值為 blog 的變數，並找出看不出 repo 的寫入。

    judge_command 不代入變數，也不回報看不出 repo 的情形；兩者取較嚴的結果。cwd 為 None 代表
    目錄看不出來。
    """
    if depth >= MAX_NESTING:
        return None
    # before 取到結尾：接在 && 之後的賦值，其後全以 && 相接才採用。內層 shell 看不到未匯出的變數
    known = {} if _NESTED_SHELL_RE.search(command) else literal_assignments(
        command, before=len(command), must_run=True)
    decisions = []
    for statement, directory in statements_with_dirs(command, cwd):
        words = [expand_known(word, known) or word for word in statement]
        start = skip_wrappers(words)
        script = nested_script(words, start) if start is not None and start < len(words) else None
        decisions.append(judge_statement(words, directory, logger, depth) if script is None
                         else judge_undecided(script, directory, logger, depth + 1))
    prefix = "".join("{}={}; ".format(name, shlex.quote(value)) for name, value in known.items())
    decisions += [judge_undecided(prefix + body, cwd, logger, depth + 1)
                  for body in quoted_substitutions(command)]
    return stricter_of(decisions)


def statements_with_dirs(command: str, cwd) -> list:
    """[(語句, 執行的目錄)]；目錄推算不出或不存在時，改用 command_target 證明得出的目錄，都沒有為 None。"""
    statements = parse_command_statements_with_dirs(command, cwd) or []
    places = [target.directory for target in command_targets(command, ("gh",), cwd) or []]
    order = [index for index, (words, _, _) in enumerate(statements) if words[:1] == ["gh"]]
    proven = dict(zip(order, places)) if len(order) == len(places) else {}
    return [(words, proven.get(index) if unknown or not directory or not os.path.isdir(directory) else directory)
            for index, (words, directory, unknown) in enumerate(statements)]


def stricter_of(decisions: list):
    """同 strictest，另計入 UNDECIDED（嚴於 ASK）。"""
    if UNDECIDED in decisions and DENY not in decisions:
        return UNDECIDED
    return strictest(decisions)


def judge_mcp(tool_name: str, tool_input: dict):
    tool = tool_name[len(MCP_PREFIX):]
    repo = "{}/{}".format(tool_input.get("owner", ""), tool_input.get("repo", ""))
    if tool not in MCP_WRITE_TOOLS or not is_blog(repo):
        return None
    if tool == "issue_write" and tool_input.get("method") == "create":
        return DENY
    return ASK


def is_blog_project(logger) -> bool:
    """session 自己的專案（非命令的 cwd）是否為 blog；無法判定一律 False。"""
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR")
    repo = remote_repo(project_dir, logger)
    if repo is None:
        logger.info("reason=project-repo-unknown dir={}".format(project_dir))
    return is_blog(repo)


# 以下供 lib 匯入失敗時使用：只看字面，寧可多擋
_GH_WORD_RE = re.compile(r"(?<![\w-])gh(?![\w-])")
_WRITE_WORD_RE = re.compile(
    r"(?<![\w-])(?:%s)(?![\w-])|(?<!\S)(?:-X|-f|-F|--method|--field|--raw-field|--input)"
    % "|".join(sorted(ISSUE_CREATE | ISSUE_WRITE | LABEL_WRITE)))
_REPO_FLAG_RE = re.compile(r"(?<!\S)(?:-R|--repo)")
_REPO_UNKNOWN_RE = re.compile(r"(?:-R|--repo|GH_REPO|repos/)[ =]?[^\s;&|]*[$`]")
_CD_RE = re.compile(r"(?<![\w-])(?:cd|pushd)\s")


def _may_write_blog(command: str, cwd, logger) -> bool:
    if not (_GH_WORD_RE.search(command) and _WRITE_WORD_RE.search(command)):
        return False
    if BLOG_REPO in command.lower() or _REPO_UNKNOWN_RE.search(command):
        return True
    if _REPO_FLAG_RE.search(command):
        return False
    return bool(_CD_RE.search(command)) or is_blog(remote_repo(cwd, logger))


def main_without_lib() -> int:
    """lib 匯入失敗時的判定。不以 0 結束，讓載入失敗看得見。"""
    logger = logging.getLogger(HOOK_NAME)
    notice = ("[blog-issue-write-guard] 守衛載入失敗：teaching-sync 比框架新，框架的 lib 缺少它要用的"
              "函式（{}）。以 /sync-pull 更新框架後恢復。".format(IMPORT_FAILURE))
    try:
        data = json.loads(sys.stdin.read())
    except ValueError as exc:
        sys.stderr.write("{}輸入無法解析：{}\n".format(notice, exc))
        return 1
    tool_name, tool_input = data.get("tool_name", ""), data.get("tool_input") or {}
    if tool_name == "Bash":
        blocked = _may_write_blog(tool_input.get("command", ""), data.get("cwd"), logger)
    else:
        blocked = tool_name.startswith(MCP_PREFIX) and judge_mcp(tool_name, tool_input) is not None
    if not blocked or is_blog_project(logger):
        sys.stderr.write(notice + "\n")
        return 1
    sys.stderr.write(notice + "這個操作可能寫入公開 repo tarrragon/blog，送出後收不回，先擋下。"
                     "寫入其他 repo 時以字面寫出 -R <owner>/<repo>。\n")
    return 2


def main() -> int:
    logger = setup_hook_logging(HOOK_NAME)
    data = read_json_from_stdin(logger)
    if data is None:
        return 0

    tool_name = data.get("tool_name", "")
    tool_input = data.get("tool_input") or {}
    decision = None
    if tool_name == "Bash":
        command = tool_input.get("command", "")
        if "gh" in command:  # 快速略過：沒有 gh 字樣就不解析
            cwd = data.get("cwd")
            decision = stricter_of([judge_command(command, cwd, logger),
                                    judge_undecided(command, cwd or os.getcwd(), logger)])
    elif tool_name.startswith(MCP_PREFIX):
        decision = judge_mcp(tool_name, tool_input)

    if decision is None:
        return 0
    if is_blog_project(logger):
        logger.info("reason=blog-project-exempt decision={} tool={}".format(decision, tool_name))
        return 0
    logger.info("decision={} tool={}".format(decision, tool_name))
    reason = build_text_or_fallback(
        lambda: {DENY: DENY_REASON, UNDECIDED: UNDECIDED_REASON, ASK: ASK_REASON}[decision],
        BLOCK_REASON_FALLBACK, HOOK_NAME, logger)
    write_hook_output(create_pretooluse_output(ASK if decision == ASK else DENY, reason))
    return 0


if __name__ == "__main__":
    sys.exit(main_without_lib() if IMPORT_FAILURE else run_hook_safely(main, HOOK_NAME))

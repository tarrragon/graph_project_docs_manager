#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.9"
# dependencies = []
# ///
"""
AskUserQuestion Option Form Check Hook - PreToolUse Hook

功能一（阻擋）：每一題的 question 要有「類別：<值>｜依據：<票號或段名>」標示，缺少或不合格
就 deny，題目不會送到用戶面前。寫在 description 不算，因為標示是給用戶看的。
功能二（只提示）：選項說明形式缺漏以 additionalContext 提示；同時有標示問題時併入 deny 理由。
受眾：模型。

三類形式缺漏：
1. option.description 空白
2. option.description 去頭尾空白後與 label 相同
3. question 含指示詞代替具體名稱

規則來源：.claude/pm-rules/askuserquestion-rules.md〈類別與依據標示（強制）〉〈選項說明最低結構〉
異常語意：fail-open（解析失敗、非預期結構、檢查拋例外一律放行並記 warning）
"""

import json
import re
import sys
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # .claude/ — for `from lib import ...`

from lib import setup_hook_logging, run_hook_safely, read_json_from_stdin  # noqa: E402
from lib.hook_io import (  # noqa: E402
    BLOCK_REASON_FALLBACK,
    build_text_or_fallback,
    emit_hook_output,
)

HOOK_NAME = "askuserquestion-option-form-check"
RULES_PATH = ".claude/pm-rules/askuserquestion-rules.md"

# 不收單獨的「這個」「以上」：常見合法用法，誤判率高
DEMONSTRATIVES = (
    "上述", "前述", "如上", "上文", "上面", "剛才",
    "這個方案", "這個選項", "這些方案", "這些選項",
)


CATEGORIES = ("授權", "品味", "用戶事實")
CATEGORY_WITHOUT_BASIS = "用戶事實"  # 只有這一類可省略依據
# 類別取到「｜」「）」或行尾，依據取到行尾；全形與半形的冒號、直線都接受
LABEL_RE = re.compile(
    r"類別[：:][ \t\u3000]*(?P<category>[^｜|）\n]*)"
    r"(?:[｜|][ \t\u3000]*依據[：:](?P<basis>[^\n]*))?"
)
# 照抄範例沒有代入的依據（<票號或段名>、{票號或段名}）視為空白
UNFILLED_RE = re.compile(r"^[<{].*[>}]$")

DENY_TEMPLATE = """[AUQ 類別標示檢查] 已擋下，題目還沒送給用戶：
{issues}
每一題的 question 結尾加一行（寫在 description 不算）：
  類別：<授權、品味、用戶事實擇一>｜依據：<票號或段名>
  - 授權：對外發布、不可逆的動作、權限設定、CLAUDE.md 與自動載入規則、要用戶動手或改變日常操作、改寫用戶既有裁定、費用安全法律與個人資料。依據寫已做完的評估
  - 品味：各選項的後果寫不出可查證的差別。依據寫已排除哪些選項的紀錄
  - 用戶事實：缺的事實只有用戶知道，依據可省略
還沒評估就先做 WRAP；可由資料決定的不要送出，自行決定並記錄。選項含數字門檻而沒有量測時，在該選項寫「無量測依據」。
條文見 {rules}〈類別與依據標示（強制）〉。"""


def _label_problem(text: str) -> Optional[str]:
    """一題的標示問題；有任一個合格標示時回傳 None。"""
    problem = "沒有「類別：」標示"
    for match in LABEL_RE.finditer(text):
        category = match["category"].strip()
        # 整個標示包在全形括號內時，收尾的「）」不算依據內容
        basis = (match["basis"] or "").strip().rstrip("）").strip()
        if category not in CATEGORIES:
            problem = f"類別「{category[:20]}」不是{'、'.join(CATEGORIES)}之一"
        elif category != CATEGORY_WITHOUT_BASIS and (not basis or UNFILLED_RE.match(basis)):
            problem = f"類別為{category}，沒有寫依據"
        else:
            return None
    return problem


def find_label_issues(questions: list) -> List[str]:
    """回傳 '第 N 題：<問題>' 清單，題號從 1 起算。結構非預期時拋 TypeError。"""
    issues: List[str] = []
    for number, question in enumerate(questions, 1):
        if not isinstance(question, dict) or not isinstance(question.get("question"), str) \
                or not isinstance(question.get("options"), list):
            raise TypeError(f"第 {number} 題的結構非預期")
        problem = _label_problem(question["question"])
        if problem:
            issues.append(f"第 {number} 題：{problem}")
    return issues


def check_labels(questions: list, logger) -> List[str]:
    """標示檢查；結構非預期或拋例外時記 warning 並視為沒有問題（放行）。"""
    try:
        return find_label_issues(questions)
    except Exception as exc:  # 檢查失敗不得擋住提問；已寫日誌與 stderr
        logger.warning("標示檢查無法執行，放行: %s", exc)
        sys.stderr.write(f"[{HOOK_NAME}] 標示檢查無法執行，放行: {exc}\n")
        return []


def build_deny_reason(label_issues: List[str], form_issues: List[str]) -> str:
    reason = DENY_TEMPLATE.format(
        issues="\n".join(f"  - {i}" for i in label_issues), rules=RULES_PATH)
    if form_issues:
        reason += "\n另有選項說明形式缺漏，請一併修正：\n" + "\n".join(f"  - {i}" for i in form_issues)
    return reason


def find_form_issues(questions: list) -> List[str]:
    """回傳 '<欄位路徑>：<缺漏類別>' 清單；非預期結構的項目略過。"""
    issues: List[str] = []
    for qi, q in enumerate(questions):
        if not isinstance(q, dict):
            continue
        text = q.get("question")
        if isinstance(text, str):
            for word in DEMONSTRATIVES:
                if word in text:
                    issues.append(
                        f"questions[{qi}].question：以指示詞「{word}」代替具體名稱"
                    )
                    break
        options = q.get("options")
        if not isinstance(options, list):
            continue
        for oi, opt in enumerate(options):
            if not isinstance(opt, dict):
                continue
            path = f"questions[{qi}].options[{oi}].description"
            desc = opt.get("description")
            label = opt.get("label")
            if desc is None or (isinstance(desc, str) and not desc.strip()):
                issues.append(f"{path}：說明空白")
            elif isinstance(desc, str) and isinstance(label, str) \
                    and desc.strip() == label.strip():
                issues.append(f"{path}：說明與 label 相同")
    return issues


def main() -> int:
    logger = setup_hook_logging(HOOK_NAME)
    try:
        input_data = read_json_from_stdin(logger)
    except (json.JSONDecodeError, EOFError):
        logger.warning("無法解析 stdin JSON，放行")
        return 0
    if not input_data or input_data.get("tool_name") != "AskUserQuestion":
        return 0

    raw_input = input_data.get("tool_input") or "{}"
    if isinstance(raw_input, str):
        try:
            tool_input = json.loads(raw_input)
        except json.JSONDecodeError:
            logger.warning("tool_input JSON 解析失敗，放行")
            return 0
    else:
        tool_input = raw_input

    questions = tool_input.get("questions") if isinstance(tool_input, dict) else None
    if not isinstance(questions, list) or not questions:
        logger.warning("tool_input 結構非預期（無 questions 清單），放行")
        return 0

    label_issues = check_labels(questions, logger)
    issues = find_form_issues(questions)
    logger.info(
        "類別標示 decision=%s questions=%d issues=%s",
        "deny" if label_issues else "allow", len(questions), label_issues or "none",
    )
    if label_issues:
        emit_hook_output(
            "PreToolUse", permission_decision="deny",
            permission_decision_reason=build_text_or_fallback(
                lambda: build_deny_reason(label_issues, issues),
                BLOCK_REASON_FALLBACK, HOOK_NAME, logger),
        )
        return 0
    if not issues:
        logger.info("通過：AUQ 選項說明形式無缺漏")
        return 0

    message = (
        f"[AUQ 選項說明形式檢查] 偵測到 {len(issues)} 處形式缺漏（僅提示，未阻擋）：\n"
        + "\n".join(f"  - {i}" for i in issues)
        + f"\n請對照 {RULES_PATH}〈選項說明最低結構〉；若有必要，修正後重送。"
    )
    emit_hook_output("PreToolUse", additional_context=message)
    logger.info("提示：%d 處缺漏：%s", len(issues), issues)
    return 0


if __name__ == "__main__":
    sys.exit(run_hook_safely(main, HOOK_NAME))

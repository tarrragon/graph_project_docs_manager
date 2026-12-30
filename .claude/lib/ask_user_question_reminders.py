"""
關鍵決策點的提醒文字。

每個常數是一則提醒：寫明由執行者依哪份規則判定，並在回覆寫明下一步。
只有流程省略（場景 #12）與批量變更前備份（場景 #15）要求以 AskUserQuestion 發問。
哪些題目交用戶、各場景由誰判定，以 .claude/pm-rules/askuserquestion-rules.md 為準；
該檔的場景表改動時，本模組同步更新。
"""


class AskUserQuestionReminders:
    """各場景的提醒文字；場景編號對應 askuserquestion-rules〈場景列表〉。"""

    DISPATCH_REMINDER = (
        "[多任務派發（場景 #7）] prompt 含多個 Ticket ID。沒有 blockedBy 且 where.files 不重疊的票"
        "直接並行派發，不問先後；派發方式由執行者依 .claude/pm-rules/parallel-dispatch.md 判定並在回覆寫明。"
    )

    DECISION_REMINDER = (
        "[決策場景] 偵測到{scenario}。先依 .claude/pm-rules/askuserquestion-rules.md〈前置關卡〉判定："
        "由執行者決定的，在回覆寫明結論與下一步；要交用戶的用 AskUserQuestion。"
        "主控有線在等候、或還有不依賴答案的工作時，改以待辦行加回覆文字提出，不開提問視窗。"
    )

    # ========================================================================
    # 場景 11: Commit 後 Handoff 確認
    # ========================================================================

    COMMIT_HANDOFF_REMINDER = (
        "[Commit 後（場景 #16、#11）] 有可重現的錯誤模式就依 .claude/pm-rules/pm-quality-baseline.md 規則 7 "
        "分流後直接記錄，不需詢問。佇列還有可做的票就續做；沒有佇列時依 "
        ".claude/pm-rules/work-selection-priority.md 選下一張，在回覆寫明。"
    )

    COMMIT_HANDOFF_SKIP16_REMINDER = (
        "[Commit 後（場景 #11）] 佇列還有可做的票就續做；沒有佇列時依 "
        ".claude/pm-rules/work-selection-priority.md 選下一張，在回覆寫明。"
    )

    # 由 post-git-commit-hook 在 commit 成功且同 Wave 沒有 pending 票時附加

    WAVE_COMPLETION_REMINDER = (
        "[Wave 完成（場景 #3）] 同 Wave 沒有 pending 票：執行 /parallel-evaluation 並為發現建票。"
        "其他 Wave 有 pending 票就續做，全部完成時走技術債整理與 /version-release check。"
        "由執行者判定並在回覆寫明；發布本身交用戶。"
    )

    # ========================================================================
    # 場景 12: 流程省略確認
    # ========================================================================

    PROCESS_SKIP_REMINDER = """============================================================
[AskUserQuestion 強制提醒] 流程省略偵測
============================================================

偵測到可能的流程省略意圖：{skip_description}

完整流程：{full_process}

用戶已說清楚省略哪一步時照做，不必再問。沒說清楚時，PM 必須使用 AskUserQuestion 確認：
- 不省略，執行完整流程 (Recommended)
- 確認省略 - 用戶明確同意
- 簡化執行 - 精簡版本

提示: ToolSearch("select:AskUserQuestion") 載入後使用。
詳見: .claude/pm-rules/skip-gate.md
============================================================"""

    # ========================================================================
    # 場景 13: 後續任務路由確認
    # ========================================================================

    POST_TASK_ROUTE_REMINDER = (
        "[{task_type} 完成（場景 #13）] 後續路由由執行者依 .claude/pm-rules/tdd-completion-routing.md "
        "判定並在回覆寫明；發布本身交用戶。"
    )

    POST_PHASE3B_ROUTE_REMINDER = (
        "[Phase 3b 完成（場景 #13）] 下一步由執行者依 .claude/pm-rules/tdd-completion-routing.md "
        "判定並在回覆寫明，之後進入 Phase 4。"
    )

    POST_PHASE4_ROUTE_REMINDER = (
        "[Phase 4 完成（場景 #13）] 執行 /tech-debt-capture 並 commit，"
        "再依 .claude/pm-rules/work-selection-priority.md 選下一張，在回覆寫明。"
    )

    # ========================================================================
    # 場景 14: parallel-evaluation 觸發確認
    # ========================================================================

    PARALLEL_EVAL_TRIGGER_REMINDER = (
        "[parallel-evaluation（場景 #14）] 情境 {scenario}（{scenario_name}）是否執行，由執行者依 "
        ".claude/skills/parallel-evaluation/SKILL.md 的觸發條件判定並在回覆寫明。"
    )

    # ========================================================================
    # 場景 15: Bulk 變更前備份確認
    # ========================================================================

    BULK_CHANGE_BACKUP_REMINDER = """============================================================
[AskUserQuestion 強制提醒] 批量變更前備份確認
============================================================

即將進行批量修改（多檔案變更）。

PM 必須使用 AskUserQuestion 確認：
- 先 commit 備份 (Recommended) - 建立回退點
- 直接開始 - 不備份
- 查看變更範圍 - 確認後再決定

提示: ToolSearch("select:AskUserQuestion") 載入後使用。
詳見: .claude/pm-rules/decision-tree.md（第八層）
============================================================"""

    # ========================================================================
    # 場景 17: 錯誤經驗改進追蹤（ticket complete 時）
    # ========================================================================

    ERROR_PATTERN_REMINDER = (
        "[錯誤經驗（場景 #17）] 本票執行期間新增或修改了 error-pattern：\n"
        "{file_list}\n"
        "有待落地的教訓且沒有對應票就建票，機械式改寫（只改出處、版本、欄位）不建票；"
        "由執行者判定並在回覆寫明。"
    )

    # 呼叫端 .format() 必須提供三個 key：sibling_count、sibling_list、
    # next_ticket_id（範例指令 `/ticket track claim {next_ticket_id}` 所需，
    # 曾因缺此參數導致呼叫端 KeyError，被外層 try/except 吞成 EXIT_ERROR）
    HANDOFF_DIRECTION_REMINDER = (
        "[Handoff 方向選擇（場景 #9）] 同 Wave 有 {sibling_count} 個 pending sibling tickets，"
        "可開始的前幾張（依選票判準排序）：\n"
        "{sibling_list}\n"
        "建議下一張: /ticket track claim {next_ticket_id}。由執行者依 "
        ".claude/pm-rules/work-selection-priority.md 決定並在回覆寫明，不問用戶。"
    )

    # 呼叫端 .format() 必須提供 sibling_count
    HANDOFF_ALL_BLOCKED_REMINDER = (
        "[Handoff 方向選擇（場景 #9）] 同 Wave 有 {sibling_count} 個 pending sibling tickets，"
        "都還有未完成前置，本次不建議票號。由執行者依 "
        ".claude/pm-rules/work-selection-priority.md 決定並在回覆寫明。"
    )

    # 線與主控共用；由 post-ticket-lifecycle-hook 在 complete 成功後輸出
    POST_TICKET_COMPLETE_CHECKPOINT_REMINDER = (
        "[結案後] 佇列還有可做的票就續做；沒有佇列時依 .claude/pm-rules/work-selection-priority.md "
        "選下一張，在回覆寫明。有可重現的錯誤模式就直接記錄，不需詢問。"
    )


# ============================================================================
# AUQ Option Pattern Detector Hook 訊息（PC-064）
# ============================================================================


class AUQOptionPatternMessages:
    """AUQ Option Pattern Detector Hook 使用的提醒訊息（PC-064 防護層 1）。"""

    REMINDER = """[AUQ Option Pattern Reminder]

你上一次回覆疑似包含選項列表（A./B./C. 等）或二元確認問句，等待用戶做決策。

先依 .claude/pm-rules/askuserquestion-rules.md〈前置關卡〉判定這一題該不該交用戶：
- 由執行者決定的：在回覆寫明結論與下一步，不列選項
- 要交用戶的：改用 AskUserQuestion 工具重新呈現，不用純文字列選項或提問（規則 1、3）
- 例外：主控有線在等候、或還有不依賴答案的工作時，已寫成待辦行的文字提問維持原樣，不改開提問視窗

若為引用文件 / 歷史回顧 / 規則寫作，忽略此提醒即可。

參考：PC-064 錯誤模式 / askuserquestion-rules 18 個場景"""


# ============================================================================
# Backward-Compatible Alias
# ============================================================================

# 保持向後相容性：舊版引用 AskUserQuestionMessages 的程式碼仍可運作
# 新程式碼應使用 AskUserQuestionReminders
AskUserQuestionMessages = AskUserQuestionReminders


# ============================================================================
# Module Guard
# ============================================================================


if __name__ == "__main__":
    import sys

    print("=" * 60)
    print("[ERROR] 此檔案不支援直接執行")
    print("=" * 60)
    print()
    print("正確使用方式：")
    print("  from lib.ask_user_question_reminders import AskUserQuestionReminders")
    print("  msg = AskUserQuestionReminders.COMMIT_HANDOFF_REMINDER")
    print()
    print("詳見各 Hook 檔案的使用範例")
    print("=" * 60)
    sys.exit(1)

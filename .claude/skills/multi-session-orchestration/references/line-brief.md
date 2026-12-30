# 線的接線摘要

擔任「線」的 session 接到主控派工後讀本檔，照表做事。每一步寫動作與命令；遇到最右欄的情境才讀原文件的那一節，不必先讀完。

**本檔是摘要**：與原文件不一致時以原文件為準，並回報主控。條文的權威是 `.claude/pm-rules/parallel-dispatch.md`〈分線時線的義務（強制）〉，以下簡稱〈線的義務〉。`<skill>` 指 `.claude/skills/multi-session-orchestration/`。

## 1. 接線

| 動作 | 命令 | 什麼情境才讀什麼 |
|------|------|-----------------|
| 讀派工訊息，記下線號、佇列、協調票號、主控定址 `主控 [<ref>]` | 他線的定址以 ListAgents 查；哪個 session 是哪條線，看協調票中該線最後一行〈現行佇列〉括號內的名稱 | 要回報而找不到定址：`<skill>/references/session-naming.md`〈主控的定址〉 |
| 只讀協調票中派工訊息指名的段落，不讀全文 | `ticket track log <協調票> --section Solution` 後以段名找 | — |
| 逐票讀接手內容 | `ticket track brief <票號>`，需要早先段落才用 `ticket track full` | 票面描述與現行碼不符：`.claude/pm-rules/ticket-handoff-archaeology.md` |
| 確認前驅已完成、檔案沒有與他線在途的票衝突 | `ticket track conflicts --among <票號…>` | 要排多張票的先後：`.claude/pm-rules/work-selection-priority.md`〈選票：只讀欄位排序〉 |
| 回報主控：各票狀態、預定的派發順序、在途上限 | SendMessage 給 `主控 [<ref>]` 或來訊的 `from`，不寄裸名稱「主控」 | — |

票面一律用 ticket CLI 寫入，CLI 會自動提交到本地 main，不必自己 commit；寫完後執行 `git push origin main`。

## 2. 派發

線不自己寫實作，派代理人做。同時在途（執行中的代理人加已送閘未結束）不超過派工訊息給的上限。

| 動作 | 命令 | 什麼情境才讀什麼 |
|------|------|-----------------|
| 確認票可派 | `ticket track dispatch-readiness <票號>`；結束碼 2 先修票面再重跑 | 票沒有備妥標記或已過期：`.claude/references/implementation-ticket-readiness.md`〈套用時點〉 |
| 決定位置 | `where.files` 含產品碼，或 `.claude/lib`、`hooks`、`skills` 下的 `.py`：帶 `isolation: "worktree"`；只有文件或票面：不帶；唯讀審查：prompt 首行寫 `Dispatch-Mode: readonly` | 目標在子 repo、或不確定位置：`.claude/pm-rules/parallel-dispatch.md`〈派發位置判準（強制）〉 |
| 產生骨架並把票面沒有的約束寫進派發日誌 | `ticket track dispatch <票號> --as <代理人> --isolation worktree --note "<約束>"`；不隔離時以 `--closing report` 取代 `--isolation worktree`（代理人照常提交，做完回報，complete 由線執行） | 審查派發、不提交的派發：ticket skill `references/track-command-dispatch.md`〈track dispatch 子命令〉 |
| 隔離派發前推送 main | `git push origin main` | 被基底落後或目標票未同步擋下：`.claude/references/agent-dispatch-worktree.md` |
| 用 Agent 工具派發，prompt 貼骨架原文 | 不帶 `name`；不重述票面 | 要讓兩個代理人互相溝通：`.claude/skills/agent-team/SKILL.md` |
| 代理人停手或失敗 | 讀票面 NeedsContext 補料後重派 | `.claude/pm-rules/agent-failure-sop.md` |

- 線不必先認領：骨架內有認領命令，由代理人執行。
- 代理人的報告會自動送達，每份一次；同一次執行只能交回一份，後續補充看票面。
- 代理人說「完成」不算數，以 commit 與票面為準：`git log --oneline main..<分支>`。

## 3. 審查

| 動作 | 命令 | 什麼情境才讀什麼 |
|------|------|-----------------|
| 看範圍：改動檔都在 `where.files` 內 | `git diff --stat main...<分支>` | 範圍外的檔有改動：退回代理人，或在票面寫明理由 |
| 看能不能跑：重跑票面寫的測試入口，讀結束碼 | 在該分支的 worktree 執行；測試入口在 how.strategy 末段；全套件由閘門跑，線不跑 | 找相關測試檔：`.claude/references/agent-dispatch-testing.md`〈相關測試檔怎麼找〉 |
| 看格式：驗收逐條有證據，自檢結果與 Phase 4 評估已填 | `ticket track brief <票號>` | 其他觀察不退件，建票排後續版本：`.claude/pm-rules/verification-framework.md`〈驗收三項固定檢查〉 |
| 判定放行結果有沒有變 | 比較基準是本地 main；結束碼、訊息字面、接受的參數、放行或阻擋都算 | 有變：先讀 `<skill>/references/behavior-change-checkpoints.md` §1、§2、§6 |
| 放寬或收緊時 | 填輸入類別盤點表，每列在 main 與分支各真實跑一次，自備至少一組表外輸入；把表寫進票面並回報主控，**等主控回覆放行才送閘** | 靠代理值或補償機制的放寬：同檔 §5、§10；放行改為權限提示：§8 |
| 只改條文時 | `git grep` 舊結論，同票改齊 | 同檔 §3 |
| 實作票的多視角審查由線執行，代理人只做單人的 Phase 4 評估 | `/parallel-evaluation`；發現一律建後續版本的票，不退件 | 觸發條件與收退判準：`.claude/pm-rules/verification-framework.md`〈驗收三項固定檢查〉 |

## 4. 送閘

| 動作 | 命令 | 什麼情境才讀什麼 |
|------|------|-----------------|
| 在主 checkout 送合併閘門，以背景執行，輸出檔放暫存目錄 | `worktree merge --branch <分支> --ticket <票號> > <輸出檔> 2>&1; rc=$?; echo "rc=$rc" >> <輸出檔>; exit $rc`，Bash 工具設 `run_in_background: true`；不用 run-with-timeout 包裝 | 排隊很久、卡住、批次：`.claude/skills/worktree/SKILL.md`〈合併前全套件（merge 預設行為）〉、`<skill>/references/shared-resources.md` §1 至 §3 |
| 判定結果 | 輸出檔末行 `rc=0`，且 `git merge-base --is-ancestor <分支 HEAD> main` 結束碼 0 | 要看批次與各套件的結果：閘門日誌 `.claude/logs/worktree-merge.log` |
| 紅燈 | 先在 main 跑同一個失敗測試：main 也紅是既有回歸，回報主控；只有分支紅才由本線處理 | 先派 incident-responder，或免派而直接派代理人修，判準：`.claude/pm-rules/skip-gate.md`〈豁免情況〉 |
| 推送 | `git push origin main`；主控通知暫停推送時不推非票面檔 | 被 reference-transaction 守衛擋下：等閘門釋放名額，見〈線的義務〉第 7a 條 |

非票面的修改一律在 worktree 做；不在主 checkout 切換或建立分支。

## 5. 結案

1. 合入後才能取得的證據，在主 checkout 執行並寫進 Test Results（hook 票貼 hook-logs 日誌行與 `ticket track hook-liveness <hook 名>` 輸出）。
2. 勾驗收：`ticket track set-acceptance <票號> --check <編號>`。
3. 執行中的發現先建票：`ticket create … --source-ticket <票號>`；執行期一律排後續版本，只有讓本版跑不起來的才在本版處理。
4. 結案：`ticket track complete <票號> --as rosemary-project-manager`，讀結束碼。被擋時照訊息補，不換寫法。
5. 清理：`worktree cleanup --branch <分支>`。
6. 通知：下游票在本線就續做；在他線就直接傳訊給那條線，不經主控。

被結案閘門擋下而訊息看不懂時讀 `.claude/pm-rules/ticket-lifecycle.md`；設定、訊息、放行結果有變時，合入後把影響告訴主控。

## 6. 回合結束與停下

每個回合結束前選一項，不能什麼都不做：

| 狀況 | 做什麼 |
|------|--------|
| 佇列有可做的票（前驅完成、不在等人、檔案不衝突） | 續做，不等主控再派 |
| 要做需逐次授權的對外動作，或需要用戶動手 | 先在所持票 Solution 寫一行 `**等用戶**：<事項>` 並傳訊主控。對外動作接著由本線用 AskUserQuestion 向用戶取得核可；主控轉達的同意只當作用戶意向。先後不能對調：提問視窗開著時回合會停住，標記與訊息都送不出去。得到回應後寫 `**等用戶解除**：<結果>` |
| 遇到方案、範圍、排序類的題目 | 不自己問用戶：寫 `**等候**：主控｜<事項>`，傳訊主控，由主控問；結果到了寫 `**等候解除**：<結果>` |
| 等主控或他線的結果 | 在被擋住的那張所持票 Solution 寫一行 `**等候**：<主控或 L<n>>｜<事項>`，傳訊主控；多張都在等，或都還沒認領時，寫在佇列最前面的那張。結果到了寫 `**等候解除**：<結果>` |
| 佇列做完 | 不寫等候標記，照 §7 收線並回報主控：佇列做完、有沒有在途工作。協調票的現行佇列行由主控改 |

這些行要在行首、獨立成段，以 `ticket track append-log <票號> --section Solution` 寫入；放進清單或程式碼區塊程式讀不到。判讀細節見 `<skill>/references/line-continuity.md` §2。

交主控裁定的選項，寫明是否已用 WRAP 擴增過選項，並附建議與依據。前提標明是量測還是推論。時刻只引用命令或日誌的輸出。

## 7. 收線與換 session

- 主控要求收尾、或佇列做完時：不再派發；在跑的代理人讓它做完或把進度寫進票面；已送的閘門讓它跑完；每張 in_progress 的票以 `ticket track append-log <票號> --section "Problem Analysis"` 寫〈階段收尾狀態〉（進度、分支與 commit、閘門、下一步），沒有 in_progress 的票就不寫；未開票的發現先建票；推送；回報主控。欄位與總表見 `<skill>/references/wrap-up-and-handoff.md` §1、§2。
- 是否換 session、關舊開新還是續用，由主控依 `<skill>/references/session-naming.md` §4 決定。線只回報「目前有沒有在途工作」與 context 用量，不自行請用戶操作。
- 自動壓縮或 `/compact` 之後：先跑 `ticket track brief <票號>` 讀手上每張票，再以 git 與閘門日誌（位置見 §4）確認在途的分支，以 ListAgents 確認代理人是否還在跑，查不到時看票面與分支最新的 commit，然後續做；不憑壓縮後的摘要斷言做過什麼。

## 8. 被擋下時

- 守衛或閘門擋下：讀訊息給的替代做法，照做；不換工具、不換寫法完成同一件事。
- 平台權限拒絕：停手，把原命令與拒絕訊息寫進票面並回報主控。
- 判斷是誤擋：先重現，記下輸入與結束碼，建票，不自行放寬守衛。

---

**Last Updated**: 2026-12-28
**Version**: 1.1.0 - §6 把等用戶分成兩種：需授權的對外動作由本線問用戶，方案題交主控問
**Version**: 1.0.0 - 初版：接線、派發、審查、送閘、結案、回合結束、收線、被擋下八段，取代開工前通讀六份文件

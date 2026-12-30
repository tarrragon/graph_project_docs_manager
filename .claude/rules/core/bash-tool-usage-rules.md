# Bash 工具使用規則

Claude Code Bash 工具的使用規範，涵蓋工作目錄、輸出處理、git 串接、git 提交範圍四大核心問題。

> **狀態不延續**：每次 Bash 呼叫都從同一個起始目錄開始，cd 與 export 不帶到下一次呼叫；大輸出存為暫存檔。
> **各規則速查表、Why/Consequence、根因圖解、chpwd 深度說明、即時協議論證、規則六調和**：`.claude/references/bash-tool-usage-details.md`

---

## 八規則一行速查

| 規則 | 核心要求 | 來源 |
|------|---------|------|
| 一：cd 只在同一次呼叫內有效 | 一次呼叫只取一個目的的結果。要換目錄時把 cd 與命令寫在同一次呼叫（`cd <dir> && <cmd>`），git 操作用 `git -C <abs>`；命令前不加「回到專案根」的 cd。uv 依用途分：skill CLI 與路徑引數相對呼叫者的命令用 `uv run --project path ...`（不改子行程 cwd），跑該目錄自己的測試套件用 `uv --directory path run pytest ...`（pytest 從 cwd 收集，`--project` 會收集到 0 個）。擋下的寫法：整個呼叫只有 cd；目標含變數；目錄不存在而之後不全是 `&&`。主線程的不延續由 `settings.json` 的 `CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR` 提供，沒有設定時主線程的 cd 一律擋下 | IMP-008 / PC-046 |
| 二：輸出機制辨識 | `run_in_background:true` → `TaskOutput(taskId)`；輸出含「Full output saved to」→ `Read(file_path)`；其餘直讀對話。預防大輸出：測試 `2>&1 \| tail -20`、一般 `\| head -100`、Grep `head_limit`、Read `offset`+`limit`。**長時間、背景或有副作用的命令（如 worktree merge）不接 `\| head`**：head 讀滿行數即關閉管線，上游再寫入收到 SIGPIPE（141）終止、後續步驟不執行，管線結束碼取自 head（0）而掩蓋失敗；改寫入檔案後再 `head`，或 `out=$(...); rc=$?` 擷取（最小重現見 details）。**輸出過濾方向**：`tail` 截斷、grep 白名單、`grep -v` 皆屬選擇性過濾，都更容易濾掉警告行——警告通常比正常輸出短且措辭不同，與輸出長度無關（實測：3 行輸出中 `tail -2`／`-3` 等常用值正好切掉第 1 行 `[Error]`；CLI 參數驗證錯誤如 argparse 的 error 前綴在頭、回吐內容在尾同屬此類）；不確定輸出結構時改用 `head` 或 `head`+`tail` 兩段皆取，grep 白名單不分大小寫：`grep -i 'warning\|error\|traceback'`（argparse 錯誤前綴是小寫 `error:`）。**寫入類 CLI 判成敗讀結束碼**：`out=$(...); rc=$?`，`rc` 非 0 一律當失敗，不看輸出外觀 | IMP-009 |
| 三：禁串接 git 寫入 | `git add && git commit` 與 `git commit && git push` 允許（實務簡化，非「唯讀命令併發安全」保證）；commit 接 push 不得用分號或換行，由守衛擋下；其餘 commit、merge、rebase、push 之間禁串接。其餘寫入操作各自獨立一個 Bash 呼叫，且同一 worktree 的 git 寫入依序發出，不在同一回應並行（並行的獨立呼叫同時執行，仍競爭同一 index）。index.lock 競爭不限寫入串接——唯讀命令（status/diff-tree/log）refresh index stat cache 時也會短暫觸發，遇到預設短暫重試，反覆失敗才查串接或殘留鎖檔；撞上 `Unable to write index` 先查 MERGE_HEAD、index.lock、status，全乾淨才單獨重跑 | IMP-046 / issue-34（30 次併發 add 命中 1 次） |
| 四：CLI backtick 不用雙引號 | 雙引號內 backtick 被當 command substitution。改用 heredoc `cmd "$(cat <<'EOF'...EOF)"`、單引號包整參數、或 Edit 直改 ticket md。看到來源不明 `command not found` / `ModuleNotFoundError` 優先查 backtick | PC-079 |
| 五：長文字用 heredoc | append-log / commit msg / ANA 結論直接 heredoc 傳 CLI，禁繞 `/tmp`。ARG_MAX ≥ 1 MB（macOS）/ 2 MB（Linux），80 行 markdown 約 3-8 KB 遠低於上限。> 100 KB 才考慮改 Edit 直改 ticket md | PC-087 |
| 六：長背景任務即時可觀察 | 需即時觀察用 `PYTHONUNBUFFERED=1 pytest -v tests/ 2>&1 \| tee /tmp/task.log`（告知 `tail -f`）；只需最終結果保留規則二 `\| tail`。雙層緩衝（fully-buffered + `\| tail` 等 EOF）使輸出檔全程 0 行 | 背景任務緩衝 spike 實驗 |
| 七：禁 pathspec / `--only` / `-o` 提交丟棄 index，禁廣域 staging 收尾合併 | `git commit -- <path>` 與 `--only`（`-o`）語意相同：皆以 HEAD 建臨時 index、填入指定路徑的 **working tree 內容**、據此 commit，等同丟棄既有 index，會吸入該路徑上他人未 stage 的編輯；`--include`（`-i`）不丟棄 index，但把指定路徑併入現有 index 一併提交，會連同 index 中他人已 staged 的檔案一起送出。並行環境（共用 working tree）三者皆禁用。正確替代：`git add <exact-path>` 精確 stage → `git diff --cached --name-only` 確認 index 只含目標檔 → 裸 `git commit`（不帶 pathspec、不帶 `--only`/`-o`/`-a`）。衝突合併與 cherry-pick、revert、rebase 進行中同受管轄：精確 add 衝突檔後以 `GIT_EDITOR=true git <操作> --continue` 收尾，不用 `git add -A`／`git add .`／`git commit -a`；非自己發起的停手回報。禁兩段式合併（`--no-commit` 後留給他 session）。收尾細節見 details.md〈規則七速查：邊界與收尾〉 | 並行 session 誤吸實測案例（以 `git apply --cached` 正確暫存後改用 pathspec 提交，誤吸另一並行 session 尚未 stage 的編輯，事後以回滾 commit 精準還原） |
| 八：CJK 聚合統計加 LC_ALL=C | `sort`/`uniq`（含 `comm`/`join`）依目前 locale collation 比較，非位元組序；系統預設 locale（僅 `LANG` 未設 `LC_ALL`/`LC_COLLATE`）下會把位元組相異的中文字串判為相等並合併計數，且無警告、總數仍守恆，唯獨分組錯誤、標籤取自被合併一方。管線各命令前加 `LC_ALL=C`，或改用 `grep -cF` 逐一 byte-exact 計數；關鍵統計結果寫入交接文件前應交叉驗證 | IMP-BAL-013（最小重現與案例見 references 詳細版） |

> **即時協議**：工具結果可疑或被大量輸出淹沒時，當下依四步處理——停手 → 重發乾淨原子命令 → 只信 raw stdout → 固定值（hash／二元 grep／整數計數）驗證。shell 若設了會輸出的 chpwd，任何 cd（含子 shell 內）都會觸發，改用 `git -C` 或絕對路徑。論證見 details.md 規則一詳細 + `tool-output-trust-rules` 規則 1-4。

> **規則七的預設與邊界**：代理人票務提交預設用 `ticket track commit`（隔離索引），規則七三步是其 fallback。核對步驟只驗檔名：對同檔內他人未 stage 的編輯、以及 add 後 HEAD 前進造成的過期 index entry 都沒有鑑別力（偵測：`git show :<path>` 對 `git show HEAD:<path>`）。全文見 details.md〈規則七速查：邊界與收尾〉。

---

**Last Updated**: 2026-12-30 | **Version**: 3.23.0（版本歷史：`.claude/references/auto-load-version-history.md`）

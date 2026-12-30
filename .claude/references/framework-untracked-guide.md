# 框架檔不進專案版控

> 何時讀：要讓專案 repo 不再包含 `.claude/` 的框架檔時；在這種專案換機器、升級框架，或改框架 skill 時。
> 狀態：**試行**。一個專案走完之前，其他專案先維持現狀（框架檔照常進版控）。

## 名詞

| 名詞 | 意思 |
|------|------|
| 框架檔 | `.claude/` 內來自 `tarrragon/claude` 的檔 |
| 專案檔 | `.claude/` 內專案自己的檔：`project-integration/`、`sync-base.json`、`sync-preserve.yaml`、`sync-skills.yaml`、`skills/version-release/.version-release.yaml`（發版設定），以及自建的 skill、代理人、hook |
| 忽略清單 | `.claude/.gitignore`，由拉取腳本產生，列出不進版控的框架檔，不要手改 |
| 主 checkout | 直接 clone 出來的那個工作目錄；`git worktree add` 建出來的 worktree 不是 |
| 鎖定版本 | `.claude/sync-base.json` 的 `last_synced_base_sha`：專案要用的框架版本（上游的 commit） |
| hook | Claude Code 或 git 在固定時機自動執行的程式 |
| 守衛 | 在工具呼叫或 git 操作時檢查規則、違規就擋下的 hook |
| session | 一次啟動到結束的 Claude Code 對話 |

## 改了之後有什麼不同

| 項目 | 框架檔進版控（預設） | 框架檔不進版控 |
|------|------|------|
| clone 之後 | 直接能用 | 要先安裝框架，再開 Claude Code |
| 別人升級框架後 | `git pull` 就跟上 | `git pull` 之後再安裝一次；開 session 時會提示 |
| 專案 repo 的 diff | 每次升級數百檔 | 只有 `sync-base.json`、忽略清單與 `.worktreeinclude`（建立 worktree 時要帶入哪些檔的清單） |
| 改框架 skill | 直接改、直接提交 | 先改為由專案追蹤，再改 |

**最重要的代價**：hook 的設定也在框架檔裡。沒有安裝框架就開 Claude Code，所有守衛都不會執行，而且不會有任何訊息。僅有的提醒是 `CLAUDE.md` 的開工前檢查（遷移時要自己加，見〈遷移〉），以及拉取腳本結束時印出的安裝命令。

## 遷移（每個專案做一次）

做之前：

- 專案已升到 3.12.0 以後的版本，並已提交。
- 進行中的分支與 worktree 先合併。
- 關閉這個專案的所有 Claude Code session。
- 確認專案根的 `.gitignore` 已有 `.claude/README.md`〈首次安裝〉第 5 步的命令印出的每一行，缺的補上並提交。少了它們，別台機器安裝後 `git status` 會多出本機狀態檔。
- 把 `.claude/templates/CLAUDE-template.md` 的〈開工前檢查：框架是否已安裝〉一節加進專案的 `CLAUDE.md` 並提交。沒有這一節，新 clone 的人不會被提醒先安裝。

以下在自己的終端機、主 checkout 的 `main` 上做。不要在其他分支或 worktree 做：合併回來時 git 會刪掉主 checkout 磁碟上的框架檔。

專案根的 `.gitignore` 有 `/.claude/` 這一行時，做法不同，見〈已經自己忽略 .claude/ 的專案〉。

### 1. 盤點改過的框架檔與自建檔

```bash
uv run .claude/scripts/sync-claude-pull.py --list-local-changes
```

輸出分「改過的框架檔」與「自建檔」兩段，自建檔各標「已追蹤」或「未追蹤」。把輸出留著，第 4 步要對。`project-integration/` 與 `sync-base.json` 這類不同步的專案檔不會列出。

「改過的框架檔」逐一處理，否則這些修改之後只留在這台機器：

| 改了什麼 | 移到哪裡 |
|---------|---------|
| `settings.json` 的 hook | `.claude/project-integration/hook-registry.yaml` |
| `settings.json` 的環境變數（`env`），以及 `permissions` 的 `allow`、`deny`、`ask`、`additionalDirectories`，全專案共用 | `.claude/project-integration/project-settings.json`。只收這些鍵，值與清單項目都要是字串；有其他鍵時整份不寫，並印出是哪個鍵 |
| `settings.json` 的其他設定（例如 `permissions.defaultMode`） | 每台機器各自放進 `.claude/settings.local.json`（它不進版控） |
| 框架 skill | 不用搬。第 2 步會讓它繼續由專案追蹤，之後拉取不再更新它 |
| 代理人、指令、hook、規則等其他框架檔 | 要保留就把相對於 `.claude/` 的路徑列進 `.claude/sync-preserve.yaml` 的 `preserve:`（沒有這個檔就新建，格式見 `.claude/README.md`〈首次安裝〉第 7 步），它繼續由專案追蹤，之後拉取不再更新它。不保留就回報 framework issue 或放棄修改 |

搬走設定之後，把 `settings.json` 裡對應的行拿掉。

「自建檔」中標「未追蹤」的、以及改過還沒提交的檔，現在先提交。`.claude/` 內的 `.py` 檔在 `main` 上直接提交會被守衛擋下，照平常的方式在 worktree 提交再合併。帶著沒提交的自建檔遷移，第 5 步會被守衛擋下。

提交並推送之後，確認下列命令沒有輸出，再做第 2 步：

```bash
git status --porcelain .claude
```

### 2. 產生忽略清單

只寫 `.claude/.gitignore` 與 `.worktreeinclude`，不動其他檔：

```bash
uv run .claude/scripts/sync-claude-pull.py --write-framework-ignore
```

輸出會逐行列出兩個檔增減的內容（數百行）。注意下列三種訊息：

| 訊息 | 意思與處理 |
|------|-----------|
| `[WARNING] 忽略後這些修改不會進版控: <檔>` | 這個改過的框架檔之後只留在這台機器。要保留就照第 1 步的表處理後重跑 |
| `保留追蹤、之後拉取不更新的框架 skill: <名稱>` | 改過的 skill，繼續由專案追蹤。要跟上框架的新版時，把修改送回上游，或自行合併 |
| `[WARNING] 下列專案檔會被 git 忽略` | 專案檔被某條忽略規則蓋到。執行 `git add -f <檔>`、提交後重跑本步驟；仍列出時，檢查專案根 `.gitignore` 與 git 全域忽略設定 |

`.worktreeinclude` 原本有內容時，框架區塊寫在檔頭，原有的行接在後面，原樣保留。

### 3. 停止追蹤

磁碟上的檔會留著：

```bash
git rm -r -q --cached .claude
git add .claude .worktreeinclude
```

### 4. 提交前核對

```bash
git ls-files .claude
cat .claude/VERSION
```

第一個命令應該只列出下列幾種：

- 第 1 步標為「已追蹤」的自建檔（含第 1 步才提交的）。
- `project-integration/`、`sync-base.json`、`sync-preserve.yaml`、`sync-skills.yaml`、`skills/version-release/.version-release.yaml`。
- 改過的框架 skill（整個 skill 目錄），以及列進 `sync-preserve.yaml` 的框架檔。
- `.claude/.gitignore`。

第二個命令應該印出版號，代表框架檔還在磁碟上。

不符時退回，再從第 1 步重來：

```bash
git reset -q
rm .claude/.gitignore
```

`.worktreeinclude` 是這次新建的就一併刪除（`rm .worktreeinclude`）；原本就有的，用 `git restore .worktreeinclude`。

### 5. 提交並推送

```bash
git commit -m "chore: 停止追蹤 .claude 框架檔"
git push
```

守衛會逐檔確認框架檔還在磁碟上而且內容沒變，可能要幾十秒（實測約 20 秒）。

**提交被擋下時**：看訊息最後的「停止追蹤框架檔」一段，它列出不符的檔；前面的其他行可能很多。先照第 4 步退回，處理列出的檔（常見原因是有沒提交的自建檔，或第 2 步之後又改了框架檔），再從第 1 步重來。

**推送被拒時**代表別人剛推送過。不要執行 `git pull --rebase`，它會刪掉磁碟上的框架檔。先退回遷移前，拉取之後從第 1 步重來：

```bash
git reset -q HEAD~1
rm .claude/.gitignore
```

`.worktreeinclude` 的處理同第 4 步的退回。處理完再拉取：

```bash
git pull
```

## 其他機器第一次跟上遷移

1. 關閉 session，確認 `git status` 沒有未提交的變更。
2. 備份只在這台機器有的設定：複製 `.claude/settings.json` 與 `.claude/settings.local.json` 到專案外。
3. `git pull`。git 會刪掉磁碟上的框架檔，這是預期行為；`settings.local.json` 會留著。
4. 照下一節安裝。

## 安裝（新 clone、新機器，或框架檔不見了）

需要 git 與 uv，並連得到 `github.com` 與 `raw.githubusercontent.com`。

只在你信任的專案安裝、開啟 Claude Code，或執行 `claude -p`。專案可以提交自己的 hook 與允許清單；`claude -p`（不開互動畫面、執行一次就結束的模式）不會詢問是否信任資料夾，hook 會直接執行。

在專案根目錄執行。`<commit>` 換成 `.claude/sync-base.json` 裡 `last_synced_base_sha` 的值。以網址執行的這個命令在 3.12.0 發版後才能執行：

```bash
uv run https://raw.githubusercontent.com/tarrragon/claude/<commit>/scripts/install-framework.py
```

裝在平常工作的分支上，該分支要已經完成遷移。之後切到遷移前的分支再切回來，框架檔會被刪（見〈哪些操作會讓框架檔消失〉）。

裝好的判準有三個，都成立才往下做。失敗時照訊息排除後重跑同一個命令：

- 結束碼 0。
- `.claude/VERSION` 有版號。
- `git status` 沒有變更，或只多出 `.claude/.sync-state.json`、`.claude/hook-logs/` 這類沒有追蹤的本機狀態檔。

裝好之後、開 Claude Code 之前，還有兩件事：

1. **`git status` 多出本機狀態檔時，補專案根的 `.gitignore`**。不補的話，下一件事建立的 `settings.local.json` 也不會被忽略，可能被提交。執行下列命令，把印出的每一行加進專案根的 `.gitignore`（沒有這個檔就新建），並提交；不必等它合併就能繼續下一件事。其中幾行不在 `.claude/` 底下，也是框架工具產生的檔，一起加。這件事每個專案只要做一次。

   ```bash
   uv run --project .claude/skills/project-init project-init gitignore-entries
   ```

2. **這台機器沒有 `.claude/settings.local.json` 時，建立它**：

   ```bash
   cp .claude/templates/settings-local-template.json .claude/settings.local.json
   ```

   然後編輯這個檔：

   - 不是 Flutter 或 Dart 專案時，先刪下列項目（註解標出範圍，所以要在刪註解之前做）：`_COMMENT_FLUTTER_START` 到 `_COMMENT_FLUTTER_END` 之間的項目、`_COMMENT_FLUTTER_DOMAINS` 到 `_COMMENT_WEBFETCH_END` 之間的網域、`Skill(dart-test-async-guardian)`。
   - 再刪註解：所有以 `_` 開頭的鍵，以及清單內以 `_` 開頭的字串（`permissions.allow` 的 `_COMMENT…`、`enabledMcpjsonServers` 的 `_FLUTTER: dart`）。清單刪完變成空的，留著空清單即可。

   你在別台機器用過這個專案時，把那台的專案專屬權限與 MCP 設定帶過來；第一次接手就略過。

安裝用的是拉取腳本，成功時的輸出和升級很像，下列內容不用處理：

- 「=== 新專案初始化提示 ===」指向 `.claude/README.md`〈首次安裝〉。那是把框架裝進新專案的流程，這裡不要照做。
- 「如需還原，執行: cp -r ...」與「請檢查變更並測試 Hook 系統」。
- 「[skill 庫檢查] 略過」：收尾時會另外讀 `tarrragon/claude-skills` 比對 skill 版本，連不到時略過，不影響安裝。
- 「偵測到 <n> 個套件版本變更」與「套件將在下次 SessionStart 自動重新安裝」：開 Claude Code 時會自動處理。

專案共用的權限與環境變數（`.claude/project-integration/project-settings.json`）不會在安裝時套用。開啟 Claude Code 並信任這個專案後，session 啟動時才併入這台機器的 `settings.local.json`；看到「重新啟動 session 後生效」時，重啟一次。併入的允許清單（`permissions.allow`）與額外目錄等於替每個信任這個專案的人加上，審查這個檔時比照審查程式碼。

磁碟上有改過的框架檔、卻沒有 `.claude/VERSION` 時，安裝會把這些檔換成上游內容，原內容存在 `.claude/.sync-conflicts/<檔>.local`。

停下時的訊息與處理。前綴是 `[install-framework]` 的訊息結束碼 1，都沒有改動專案的檔：

| 訊息 | 處理 |
|------|------|
| 目前目錄不在 git repo 內 | 到專案根目錄再執行 |
| 讀不到 .claude/sync-base.json 的鎖定版本，或值不是 40 碼的 commit | 確認已 `git pull`，且這個檔沒有未解的合併衝突 |
| 取得框架失敗 | 檢查網路與 `github.com` 的連線後重跑 |
| 鎖定的上游 commit 取不到 | 不會改裝最新版；請升級框架的人確認 `sync-base.json` 的值 |
| 鎖定的版本早於 3.12.0 | 在已安裝框架的機器把專案升到 3.12.0 以後 |

前綴不是 `[install-framework]` 的訊息來自拉取腳本，照該訊息處理。

## 別台機器升級框架之後

`git pull` 只帶來「專案要用哪一版」，框架檔還是舊的。開 session 時會出現下列提示，兩則同時出現時照順序處理。

**第一則**：「<n> 個已忽略的框架檔仍被 git 追蹤」。關閉 session，在主 checkout 的 `main` 照提示印出的命令執行並提交。命令依專案的忽略規則產生，以提示印出的為準。沒處理時，下面的安裝會中止。

**第二則**：「這台機器的框架是 <舊版>，專案使用 <新版>」。關閉 session，執行下列命令，再重新啟動：

```bash
uv run .claude/scripts/sync-claude-pull.py --install
```

框架檔還在磁碟上時用這個命令；不在時用〈安裝〉的命令。兩者裝的都是鎖定版本。

改過的框架檔會保留並合併，自建檔留在原位。有衝突時以結束碼 1 結束，同一行衝突在原檔留下標記，解法與一般拉取相同（見 `.claude/commands/sync-pull.md`）。

**由你升級框架時**照常用 `/sync-pull`，提交 `sync-base.json`、`.claude/.gitignore` 與 `.worktreeinclude` 的變更。由專案追蹤的框架 skill 與列進 `sync-preserve.yaml` 的框架檔不會隨升級更新。

提示只在 `.claude/.gitignore` 由工具產生的專案出現。它只提示，不安裝、也不連網。

## 改框架 skill

先在主 checkout 的 `main` 把它改為由專案追蹤，再動手改：

```bash
uv run .claude/scripts/sync-claude-pull.py --track-skill <名稱>
uv run .claude/scripts/sync-claude-pull.py --commit-delta
```

第二個命令負責提交；含 `.py` 的 skill 在 `main` 上直接 `git commit` 會被守衛擋下。只在 `main` 做：在其他分支改為追蹤並提交後，切回沒有它的分支時，git 會把整個 skill 目錄刪掉。之後修改這個 skill 的 `.py` 檔，照平常的方式在 worktree 提交。

改完的內容要送回上游時，用 `skill-sync`（第一個命令的輸出會提示指令）。

在 worktree 裡改框架檔不會進任何提交。要改框架 skill，先照上面的命令在主 checkout 的 `main` 改為由專案追蹤，再建立 worktree。

改過的代理人等框架檔在遷移之後才想追蹤時，用 `git add -f <檔>` 並提交，之後的拉取不再覆寫它。

## 在 sync-preserve 列出的目錄新增檔案

`sync-preserve.yaml` 列了整個目錄時，遷移後在裡面新增的檔案，`git status` 不會列出。做法二選一：

- `git add -f <檔>` 後提交。
- 先拉取一次，忽略清單會補上這個檔的例外，之後 `git add <檔>` 即可。

兩種做法之後的拉取都可能改到 `.claude/.gitignore`，一併提交。

## 哪些操作會讓框架檔消失

| 操作 | 結果 | 怎麼辦 |
|------|------|--------|
| 切到遷移前的分支再切回來 | 框架檔被刪 | 重新安裝 |
| 其他機器第一次以 `git pull` 跟上遷移 | 框架檔被刪，是預期行為 | 照〈其他機器第一次跟上遷移〉做 |
| 遷移的推送被拒後執行 `git pull --rebase` | 框架檔被刪 | 不要執行，照〈遷移〉第 5 步退回；已經執行就重新安裝 |
| 在其他分支或 worktree 做遷移，再合併回 `main` | 主 checkout 的框架檔被刪 | 只在主 checkout 的 `main` 遷移；已經發生就重新安裝 |
| 在其他分支把 skill 改為追蹤，再切回沒有它的分支 | 整個 skill 目錄被刪 | 只在 `main` 改為追蹤；已經發生就重新安裝 |
| `git clean -fdx` | 框架檔與 `settings.local.json` 都被刪；後者裝不回來 | 執行前先備份 `settings.local.json`；之後重新安裝 |
| 在 worktree 改了框架檔後清理 worktree | `worktree cleanup` 會停下並列出檔名；Claude Code 在代理人結束時自動移除的 worktree 不經檢查，改過的框架檔會遺失 | 要留的檔在代理人結束或清理之前先移到 worktree 以外；確定不要時加 `--discard-ignored` 重跑，`--force` 沒有用 |

要在 worktree 裡改某個框架 skill 並保住修改，先在主 checkout 的 `main` 用 `--track-skill` 把它改為由專案追蹤，再建立 worktree（見〈改框架 skill〉）。

`worktree create` 會把框架檔帶進新的 worktree，並印出「已帶入框架 <n> 檔」。`worktree cleanup` 停下而你確定不要那些修改時，執行：

```bash
worktree cleanup --branch <分支> --discard-ignored
```

## CI

只跑專案自己的測試時不需要框架。會用到框架的 CLI 時，在 checkout 之後加上〈安裝〉的命令。

## 已經自己忽略 .claude/ 的專案

專案根的 `.gitignore` 有 `/.claude/` 這一行時，照 `.claude/references/framework-untracked-existing-ignore.md` 做。

## 取捨與還沒有實測的部分

Windows、Linux、雲端 session 與 CI 都還沒有實測。完整清單與不採用其他做法的理由見 `.claude/references/framework-untracked-rationale.md`。

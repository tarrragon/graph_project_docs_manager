# 框架檔不進專案版控：已經自己忽略 .claude/ 的專案

> 何時讀：要讓專案 repo 不再包含框架檔，而專案根的 `.gitignore` 已有 `/.claude/` 這一行時。
> 本文提到的〈遷移〉與〈改框架 skill〉在 `.claude/references/framework-untracked-guide.md`，名詞與安裝步驟也在那裡。

## 已經自己忽略 .claude/ 的專案

專案根的 `.gitignore` 有 `/.claude/` 這一行時，git 不會讀 `.claude/.gitignore`，專案檔也一起被忽略：合併閘門（`worktree merge` 合併前的測試檢查）讀不到測試宣告。`--write-framework-ignore` 會停下並要求先移除那一行。

這類專案照下列順序做，不照〈遷移〉的步驟。〈遷移〉開頭的「做之前」同樣適用。以下也要在自己的終端機、主 checkout 的 `main` 上做：在 Claude Code 內執行第 4 步的 `git add` 會被守衛擋下。

1. 從專案根 `.gitignore` 移除 `/.claude/`，改加入本機狀態的條目（清單由 `.claude/README.md`〈首次安裝〉第 5 步的命令印出），只提交這一個檔。這時整個 `.claude/` 都是未追蹤，用 `git add -A` 會把框架一起提交。

   ```bash
   git add .gitignore
   git commit -m "chore: .gitignore 改列框架的本機狀態檔"
   ```

2. 盤點。把輸出留著，第 4 步要對。自建檔此時標「未追蹤」，是預期的，留到第 4 步一起提交。改過的框架檔只看〈遷移〉第 1 步的那張表處理，表後面的提交與確認不用做；框架 skill 例外，留到本節第 5 步。

   ```bash
   uv run .claude/scripts/sync-claude-pull.py --list-local-changes
   ```

3. 產生忽略清單：

   ```bash
   uv run .claude/scripts/sync-claude-pull.py --write-framework-ignore
   ```

   出現「[WARNING] 忽略後這些修改不會進版控」時，照〈遷移〉第 2 步的說明處理。

   出現「[WARNING] 下列專案檔會被 git 忽略」時，對列出的檔執行 `git add -f <檔>`，再重跑這個命令，直到不再列出，才做第 4 步。略過的話，這些自建檔不會進版控，要到下一次拉取才會再提醒。

   專案有 `.claude/skills/version-release/.version-release.yaml` 時，警告不會列出它，也要執行 `git add -f .claude/skills/version-release/.version-release.yaml`，再重跑這個命令。

4. 把專案檔納入版控。第一個命令看起來會撤掉第 3 步加的檔，但忽略清單已經替它們開了例外，第二個命令會加回來：

   ```bash
   git rm -r -q --cached --ignore-unmatch .claude
   git add .claude .worktreeinclude
   git ls-files .claude
   ```

   拿第 2 步的輸出逐項核對最後一個命令的結果：

   - 應該有：每個自建檔、`project-integration/` 與 `sync-base.json` 等專案檔、專案有的 `.version-release.yaml`、列進 `sync-preserve.yaml` 的框架檔，以及 `.claude/.gitignore`。少了自建檔就回第 3 步。
   - 還不會有：改過的框架 skill，第 5 步才加入。
   - 不該有：其他框架檔。

   自建檔含 `.py` 時，在 `main` 上提交會被守衛擋下。先對那些檔執行 `git restore --staged <檔>`，再提交其餘的：

   ```bash
   git commit -m "chore: 框架檔不進版控"
   ```

   提交後，把那些 `.py` 檔**移動**（不是複製）到 worktree 的相同位置，在那裡提交再合併回 `main`。留在原位的話，git 會拒絕合併。

5. **改過的框架 skill 在這條路徑上不會自動保留追蹤，也沒有警告**。第 2 步列出的 skill 逐一執行〈改框架 skill〉的兩個命令。漏掉這一步，修改只留在這台機器。
6. 推送。提交前要退回，照〈遷移〉第 4 步的退回做。

其他機器跟上時，框架檔會留在磁碟上，但 `git pull` 會直接用版控的內容覆蓋同名的自建檔與專案檔，沒有提示。那台機器上有自己的修改時，先把 `.claude/` 複製到專案外，再執行 `git pull`。

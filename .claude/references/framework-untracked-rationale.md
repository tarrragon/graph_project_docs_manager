# 框架檔不進專案版控：取捨與未實測的部分

> 何時讀：評估要不要讓專案 repo 不再包含框架檔，或想知道哪些環境還沒有實測時。
> 步驟在 `.claude/references/framework-untracked-guide.md`。

## 為什麼不用其他做法

| 做法 | 不採用的理由 |
|------|------------|
| Claude Code plugin | 元件名稱會加上前綴，既有命令與 skill 名稱全部要改；plugin 不載入 `rules/`；框架內大量引用 `.claude/` 開頭的路徑 |
| git submodule | 專案檔與框架檔在同一個目錄，submodule 放不下專案檔 |
| 符號連結 | `.claude` 是符號連結時，Claude Code 拒絕建立 worktree |
| 只忽略一部分框架檔 | 新 clone 會有 `settings.json` 卻沒有 hook 腳本，工具呼叫被擋下 |

## 還沒有實測的部分

- Windows 與 Linux：遷移、`git pull` 刪檔時檔案被占用、安裝命令。
- Claude Code 雲端 session 與各家 CI。
- 以網址執行安裝命令：發版後才有這個檔。實測用的是本機的同一支腳本與本機假上游。
- 第一次執行時 uv 需要下載相依套件的情況。
- 互動 session 從未信任過這個資料夾時，hook 會不會在你確認信任之前執行：官方文件沒有寫，也沒有實測。
- Claude Code 在代理人結束時自動移除 worktree 時的框架檔遺失：沒有實跑。
- 把改過的框架 skill 以 `skill-sync push` 送回上游。
- 真實下游專案的完整遷移。實測用的是拋棄式專案。
- 遷移不會縮小 repo 的歷史。

---
id: IMP-056
title: chpwd Shell Hook 大量 ls 輸出淹沒代理人工具結果
category: implementation
severity: medium
first_seen: 2026-04-11
---

# IMP-056: chpwd Shell Hook 大量 ls 輸出淹沒代理人工具結果

## 症狀

代理人派發到 worktree 後，回報完成但 worktree 無任何變更或 commit。代理人看似正常執行但實際上未完成任何修改。

## 根因

用戶的 zsh 設了會輸出的 `chpwd` hook（切換目錄時自動執行 `ls`）。沒有這種設定的機器不受影響。當代理人使用 `cd` 切換到 worktree 目錄時：

1. `chpwd` hook 自動執行 `ls`，輸出整個目錄的檔案列表（80+ 行）
2. 大量噪音輸出佔用代理人的 tool call 結果空間
3. 代理人的實際 git/test 命令結果被噪音淹沒
4. 代理人無法正確判斷命令執行結果，導致後續操作偏離

## 觸發條件

- 代理人使用 Bash 工具執行包含 `cd` 的命令
- 用戶 shell 配置了 `chpwd`、`precmd` 或類似的目錄切換 hook
- worktree 目錄或主專案目錄檔案數量多

## 防護措施

1. 先確認本機有沒有會輸出的 chpwd：`zsh -ic 'typeset -f chpwd; print -l $chpwd_functions'`。沒有就不需要下列防護。
2. 有的話，主線程與代理人都改用不換目錄的寫法：git 用 `git -C <abs>`，讀寫檔案用 Read／Edit／Write 加絕對路徑，uv 用 `--project` 或 `--directory`。子 shell 內的 cd 同樣會觸發，不能當作隔離。
3. 結果已經被淹沒時，停手並重發乾淨命令，不以預期填補（`tool-output-trust-rules` 規則 1、4）。

## 變體：chpwd 輸出被捕獲進 redirect 致下游處理拿到假資料（near-miss）

**症狀**：`(cd "$DIR" && cmd | sort) > file.txt` 後，`file.txt` 開頭混入該目錄的 `ls` 列表（chpwd 在 cd 當下印出），使檔案**非完全排序**；後續 `comm -23 file.txt other.txt` 因 comm 要求輸入嚴格排序而產生大量假差異。

**根因**：即使用子 shell `()` 隔離工作目錄，chpwd hook 仍在子 shell 內的 cd 當下執行 `ls`，其 stdout 與後續命令的 stdout 一起被 `>` 重導向**捕獲進檔案**。子 shell 只隔離 cwd 變更，不抑制 chpwd 的副作用輸出。

**Consequence（為何嚴重）**：這不是「輸出變吵」而是「資料被靜默污染」。實證：孤兒比對 `comm` 得到假的 2610 筆（實為 751），PM 差點據此向用戶誤報「sync-push --clean 會災難性刪除 2610 檔」。被污染的中介檔讓錯誤結論看似有憑據。

**Action（防護）**：

| 情境 | 錯誤 | 正確 |
|------|------|------|
| 需在某目錄跑 git 並捕獲輸出 | `(cd "$D" && git ls-files \| sort) > f` | `git -C "$D" ls-files \| sort > f`（不 cd，不觸發 chpwd） |
| 必須 cd 且要捕獲 | 直接 `>` 捕獲 | 先確認輸出無 chpwd 污染（`head` 檢視），或在子 shell 內 `unfunction chpwd` |
| 用 comm 前 | 假設「sort 過就排序正確」 | 確認排序檔無前置雜訊；用 `sort -c f` 驗證已排序 |

**識別信號**：comm/diff 結果數量遠超預期（near-100% 差異）、排序檔開頭出現不屬於命令輸出的目錄列表 → 優先懷疑 chpwd 污染。

## 相關

- IMP-008: Bash 工作目錄污染（cd 持久化問題）
- .claude/rules/core/bash-tool-usage-rules.md 規則一

---

**Last Updated**: 2026-06-10 — 禁用詞修正：變體標題與本 footer 共 2 處用詞改為「假資料」+ 自稱「本 PC」→「本 pattern」（IMP 類非 PC 類）（文件交叉引用稽核）。

**Last Updated**: 2026-06-07 — 新增「變體：chpwd 輸出被捕獲進 redirect 致 comm 假資料」（near-miss：假 2610 孤兒差點誤報災難性刪除，實為 751）+ `git -C` 正確做法。

**Last Updated**: 2026-12-30 — 防護改為先確認本機有沒有會輸出的 chpwd；更正「子 shell 不觸發」，與變體段的實測一致。

**Last Updated**: 2026-10-07 — 方法 uv 旗標由不存在的 `-d` 改為 `--directory`（uv 0.8.13 實測）。

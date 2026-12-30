# project-analysis 版本紀錄

新到舊。版號規則見 skill-design-guide `references/writing-the-body.md`〈版號規則：合併時才取號〉：權威是 `SKILL.md` frontmatter 的 `metadata.version`，本檔首條必須與它相等。

**Version**: 1.1.3（2026-12-30）— 本版變更：

- **三個規則檔改為碰到符合的檔才載入**：`observability-rules`、`quality-common` 在讀寫程式碼檔時載入，`test-assertion-design-rules` 在讀寫測試檔時載入，內文不變。每回合常駐量約少 6.5k token。會觸發的動作與例外寫在 `rules/README.md`「條件載入」；第一次寫這類新檔前先 Read 對應的規則檔。

**Version**: 1.1.2（2026-12-28）— 本版變更：

- **框架問題依角色記錄**：主控方建票，使用框架的專案回報 framework issue、不在本地建票。路徑 A 不再要求 consumer 建驗證票，拉到含 fix-version 的版本後在同一則 issue 以 `observe` 回報實測結果。
- **開發上游的宣告放寬**：框架檔不進版控的專案以 `--track-skill` 把 skill 改為專案追蹤，即視為宣告為該 skill 的開發上游。
- **consumer 的框架寫入範圍**：`pm-quality-baseline` 規則 7 註明框架目的地由主控方寫入，consumer 只在本地新增 error-pattern，其餘寫進 framework issue。
- **凍結分流表同步**：`version-progression` 的「框架問題」列改為 consumer 不建修改 `.claude/` 的本地票，本專案自己的檔照一般專案票建。

**Version**: 1.1.1（2026-11-19）— 版本紀錄由 `SKILL.md` 檔尾移到本檔。原本檔尾的版號行與 frontmatter 不一致（擷取到的是較舊的 1.0.0 行），且本 skill 缺少慣例要求的 `CHANGELOG.md`。工序內容不變。

**Version**: 1.1.0（2026-09-16）— 多視角審查（情境 G）後修正：模式判定拆為兩道分流（補收件方射程與其處置分支）；步驟 1 的 `README.md` 改引用 C3 全集、新增 CLI 執行環境項、補停手後的正向出口；盤點步驟的路由改用章節名而非編號；工具限制條款去寫死計數改為路由並補 Consequence；規格論證的複製壓為主張句加路由；相關表增列 `foundation-design` 接手模式的分工。

**Version**: 1.0.0 — 初始建立。工序由 Legacy Code 接手處理標準化流程剝除吸收成分而來；模式在本工序的流程層宣告一次，各步驟不再各自判斷。

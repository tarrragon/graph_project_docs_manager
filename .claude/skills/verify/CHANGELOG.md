# verify 版本紀錄

新到舊。版號權威是 `SKILL.md` frontmatter 的 `metadata.version`，本檔首條必須與它相等；規則見 `skill-design-guide` skill 的〈版號規則：合併時才取號〉。

**Version**: 1.0.0（2026-12-31）— 首次取號，涵蓋取號前（2026-11-04）累積的內容：

- 檔案監看實機驗證配方：fseventsd 健康閘門、金絲雀探針、事件 seq 連續判讀、中斷時的 trap 收尾。
- 監看目錄取 App 的 `workspace.path`；判定通過須有實驗檔的 add／remove 事件。
- `vm_log` 遇到截斷字串時以 `getObject` 取全文。

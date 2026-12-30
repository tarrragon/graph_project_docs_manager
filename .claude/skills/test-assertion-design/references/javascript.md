# JavaScript 語言包：斷言落地規則（Jest）

> 判準見同 skill 的 `SKILL.md`。本檔收 JS／Jest 的具體精度數字與目錄規定，自專案規則檔逐字移入。各規則的理由與實證見 `.claude/references/test-assertion-design-details.md`。<!-- portability-allow: 補充說明，規則內容已寫在本檔 -->

## 斷言落地規則

| 規則 | 核心約束 | 豁免 |
|------|---------|------|
| 1 主套件禁絕對計時門檻 | `tests/unit/` `tests/integration/` 禁用 `toBeLessThan(Nms)` 作 pass-fail 斷言 | mock 固定回傳值（需加註解標明非效能 SLA）；`tests/perf/` 內 |
| 2 計時斷言集中 perf | 計時斷言全數放 `tests/perf/`，走 `npm run test:perf` 獨立執行 | — |
| 3 toBeCloseTo 精度 ≤ 2 | `toBeCloseTo(v, numDigits)` 的 `numDigits` 不得 > 2 | 確定性整數計算（如 `5/5=1.0`，需同行附加說明） |
| 4 快取驗證禁計時比較 | 禁 `secondRunTime < firstRunTime * N`；改用命中率 `getHitRate()` 或 `toBe` 參考比較 | — |

> 識別真實計時（不適用 mock 豁免）：斷言對象為 `Date.now()` / `performance.now()` / `getTimestamp()` 差值。

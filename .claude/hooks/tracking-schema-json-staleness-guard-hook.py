#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""保留給舊註冊的空殼：讀完輸入就以 0 結束，不輸出、不做判斷。

不能刪：舊 settings.json 或 settings.local.json 直接註冊時，缺檔會讓 uv run
以 2 結束，擋下所有 Bash 命令；自留 hook-dispatch-registry.json 的專案則每次
執行 Bash 都會看到缺檔錯誤。

可以刪的條件：拉取已會列出「註冊了但檔案不存在」的 hook，且隔了一個主版本。

tracking_schema.json 是否過期，由 doc skill 的 tests/test_schema_export.py 檢查。
"""

import sys

# 舊版 ticket track commit 會以模組載入本檔，載入時不可讀 stdin
if __name__ == "__main__":
    sys.stdin.buffer.read()  # 以位元組讀，非 UTF-8 輸入不會解碼失敗

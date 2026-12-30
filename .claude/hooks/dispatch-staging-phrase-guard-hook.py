#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""保留給舊 settings.json 的空殼：讀完輸入就以 0 結束，不輸出、不做判斷。

不能刪：舊 settings.json 或 settings.local.json 的註冊還在時，缺檔會讓
uv run 以 2 結束，擋下所有代理人派發。

可以刪的條件：拉取已會列出「註冊了但檔案不存在」的 hook，且隔了一個主版本。
"""

import sys

# 以位元組讀，非 UTF-8 輸入不會解碼失敗
sys.stdin.buffer.read()

"""Ticket ID 與 wave 的解析與配號。

根票號為 `<標籤>-<流水號>`，子票號為 `<父票>.N`。根票序號可由使用者指定，或在
未指定時自動配號；自動配號的掃描來源見 ticket_builder.get_next_tagged_seq
（並行 session 各自持有工作區，只看本地會配出重複 ID）。

自 commands/create.py 抽出（分群結論第 A 群），介面單純——輸入 args 與版本，輸出
(版本, ticket_id, wave) 三元組。
"""
from __future__ import annotations

import argparse
import itertools
from typing import Iterator, Optional

from ticket_system.lib.claude_lib_loader import load_claude_lib
from ticket_system.lib.constants import (
    MAX_CHILDREN_WARNING_THRESHOLD,
    MAX_TICKET_DEPTH,
)
from ticket_system.lib.depth import compute_depth
from ticket_system.lib.messages import (
    ErrorEnvelope,
    WarningMessages,
    format_error,
    format_warning,
)
from ticket_system.lib.paths import get_ticket_state_root
from ticket_system.lib.ticket_builder import (
    format_child_ticket_id,
    format_tagged_ticket_id,
    get_next_child_seq,
    get_next_tagged_seq,
    ticket_id_in_use,
)
from ticket_system.lib.ticket_validator import (
    extract_wave_from_ticket_id,
    validate_ticket_id,
)


def load_ticket_tag(component: str) -> Optional[str]:
    """取得本複本的標籤；取不到時輸出錯誤與指引並回傳 None（不改用舊格式）。"""
    module = load_claude_lib("ticket_id_tag")
    if module is None:
        hint = "找不到 .claude/lib/ticket_id_tag.py，請重新執行 sync-pull"
    else:
        try:
            return module.get_or_create_tag(get_ticket_state_root())
        except module.TicketTagError as exc:
            hint = str(exc)
    print(format_error(ErrorEnvelope(
        component=component,
        action="resolve_ticket_id",
        errno="TICKET_TAG_UNAVAILABLE",
        hint=hint,
    )))
    return None


def iter_root_ticket_ids(component: str) -> Optional[Iterator[str]]:
    """依序產生未使用的根票號 `<標籤>-<流水號>`；標籤取不到時回傳 None。

    呼叫端須持有 create_id_allocation_lock 直到票檔落盤，預演除外。
    """
    tag = load_ticket_tag(component)
    if tag is None:
        return None
    start = get_next_tagged_seq(tag)
    return (format_tagged_ticket_id(tag, seq) for seq in itertools.count(start))


def resolve_ticket_id_and_wave(args: argparse.Namespace, version: str) -> Optional[tuple]:
    """Step 1: 解析版本和 Ticket ID。

    Args:
        args: 命令行參數
        version: 已解析的版本號

    Returns:
        (version, ticket_id, wave) 或 None（失敗）
    """
    wave = args.wave

    if args.parent:
        # 建立子任務 ID（總是自動遞增，忽略 --seq）
        child_seq = get_next_child_seq(args.parent)
        if args.seq is not None:
            print(format_warning(
                WarningMessages.SEQ_IGNORED_WITH_PARENT,
                seq=args.seq,
                child_seq=child_seq,
            ))
        ticket_id = format_child_ticket_id(args.parent, child_seq)

        # 深度上限檢查（協議 v2）：沿 parent_id 鏈計算新子任務深度，
        # 超過 MAX_TICKET_DEPTH 時 warn（深度 == MAX 為合法最深層，裁決 E）（不硬擋，留旁路）。深度沿 parent_id 鏈
        # 而非 ID 字串數點（linux F1 fatal 教訓）。
        new_depth = compute_depth(args.parent, version) + 1
        if new_depth > MAX_TICKET_DEPTH:
            print(format_warning(
                WarningMessages.DEPTH_LIMIT_REACHED,
                ticket_id=ticket_id,
                depth=new_depth,
                max_depth=MAX_TICKET_DEPTH,
            ))

        # 扇出 warning：父票 children 數超閾值時 warn（不硬擋）。
        existing_children_count = child_seq - 1
        if existing_children_count >= MAX_CHILDREN_WARNING_THRESHOLD:
            print(format_warning(
                WarningMessages.CHILDREN_COUNT_HIGH,
                parent_id=args.parent,
                count=existing_children_count,
                threshold=MAX_CHILDREN_WARNING_THRESHOLD,
            ))

        # 從 parent_id 中提取 wave
        extracted_wave = extract_wave_from_ticket_id(args.parent)
        if extracted_wave is not None:
            wave = extracted_wave
    else:
        # 建立根任務 ID
        if not wave:
            print(format_error(ErrorEnvelope(
                component="create",
                action="resolve_ticket_id",
                errno="MISSING_WAVE_PARAMETER",
                hint="建立根任務必須提供 --wave 參數（子任務則用 --parent 自動繼承 wave）",
            )))
            return None

        if args.seq is None:
            ids = iter_root_ticket_ids("create")
            if ids is None:
                return None
            ticket_id = next(ids)
        else:
            # 顯式 --seq 模式：尊重用戶意圖，撞號報錯退出（不覆寫、不自動跳號）。
            tag = load_ticket_tag("create")
            if tag is None:
                return None
            ticket_id = format_tagged_ticket_id(tag, args.seq)
            if ticket_id_in_use(ticket_id):
                print(format_error(ErrorEnvelope(
                    component="create",
                    action="resolve_ticket_id",
                    errno="TICKET_ID_ALREADY_EXISTS",
                    hint=(
                        f"顯式 --seq {args.seq} 對應的 Ticket ID 已存在: {ticket_id}。"
                        f"請改用其他 --seq，或省略 --seq 由系統自動配下一個可用序號"
                    ),
                )))
                return None

    # 驗證 Ticket ID
    if not validate_ticket_id(ticket_id):
        print(format_error(ErrorEnvelope(
            component="create",
            action="resolve_ticket_id",
            errno="INVALID_TICKET_ID_FORMAT",
            hint=f"Ticket ID 格式無效: {ticket_id}（預期: <標籤>-<流水號>）",
        )))
        return None

    return (version, ticket_id, wave)

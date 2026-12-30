// 主控狀態提示的純函式：定期全套件狀態檔解析、提示項目的組成與去重、固定文字、喚醒判定。
// 有 $ 的流程在 masterNoticeFlow.ts。

import type { LineStatusReport, MasterNoticeState, NoticeItem, PeriodicBlockedResult } from '../types'
import { staleItemText } from './continuity'

/** 定期全套件狀態檔（相對主 checkout），寫入端為 worktree skill 的 gate_periodic.py。 */
export const PERIODIC_STATE_PATH = '.claude/logs/merge-gate-periodic.json'
/** 提示的送出紀錄檔（相對主 checkout）。 */
export const MASTER_NOTICE_LOG_PATH = '.claude/hook-logs/line-board/master-notice.log'
/** 一次提示最多列出的項數；只有列出的項目記為已送。 */
export const NOTICE_MAX_ITEMS = 5
/** 項目未送出滿此時間才喚醒主控。 */
export const WAKE_AFTER_MS = 10 * 60_000
/** 兩次喚醒的最短間隔。 */
export const WAKE_INTERVAL_MS = 30 * 60_000
/** 狀態檔讀不到時的項目鍵。 */
const PERIODIC_UNREADABLE_KEY = 'periodic-unreadable'
export const EMPTY_MASTER_NOTICE: MasterNoticeState = { items: [], firstSeenAt: {}, sentKeys: [], lastWakeAt: null }

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)
const textOrNull = (value: unknown): string | null => (typeof value === 'string' && value !== '' ? value : null)

/** 讀狀態檔的 blocked：沒有此欄為空清單；JSON 無效或 blocked 不是物件回 error。 */
export function parsePeriodicBlocked(text: string): PeriodicBlockedResult {
  let state: unknown
  try {
    state = JSON.parse(text)
  } catch (error) {
    // 原因隨回傳值帶到提示文字
    return { kind: 'error', message: `JSON 無效（${String(error)}）` }
  }
  const blocked = isRecord(state) ? (state.blocked ?? {}) : null
  if (!isRecord(blocked)) return { kind: 'error', message: 'blocked 不是物件' }
  const suites = Object.keys(blocked).sort().map(suite => {
    const raw = blocked[suite]
    const info = isRecord(raw) ? raw : {}
    return { suite, since: textOrNull(info.since) ?? '時間不明', culprit: textOrNull(info.culprit), ticket: textOrNull(info.ticket) }
  })
  return { kind: 'ok', suites }
}

/** 本輪的提示項目：過期項在前，其後是暫停中的套件（或狀態檔讀不到）。 */
export function noticeItems(report: LineStatusReport, blocked: PeriodicBlockedResult): NoticeItem[] {
  const stale = report.stale.map(item => ({ key: `stale:${item.kind}:L${item.lane}`, text: staleItemText(item) }))
  if (blocked.kind === 'error') return [...stale, { key: PERIODIC_UNREADABLE_KEY, text: `定期全套件狀態檔讀不到：${blocked.message}` }]
  const suites = blocked.suites.map(({ suite, since, culprit, ticket }) => ({
    key: `blocked:${suite}:${since}`,
    text: `定期全套件暫停 ${suite}：自 ${since}，定位 ${culprit?.slice(0, 12) ?? '未定位'}，票 ${ticket ?? '未建票'}`,
  }))
  return [...stale, ...suites]
}

/** 以本輪項目更新狀態：新鍵記首次出現時間，消失的鍵從首次出現時間與已送清單移除（再發生會重新提示）。 */
export function reconcileNotices(state: MasterNoticeState, items: readonly NoticeItem[], nowMs: number): MasterNoticeState {
  const keys = new Set(items.map(item => item.key))
  const firstSeenAt = Object.fromEntries([...keys].map(key => [key, state.firstSeenAt[key] ?? nowMs]))
  return { ...state, items: [...items], firstSeenAt, sentKeys: state.sentKeys.filter(key => keys.has(key)) }
}

/** 未送過的項目，依 items 順序。 */
export function pendingNotices(state: MasterNoticeState): NoticeItem[] {
  return state.items.filter(item => !state.sentKeys.includes(item.key))
}

/** 提示的固定文字（附加與喚醒相同）。 */
export function formatNotice(pending: readonly NoticeItem[]): string {
  const listed = pending.slice(0, NOTICE_MAX_ITEMS)
  const rest = pending.length - listed.length
  return [
    '[主控狀態提示] 以下項目上次提示之後才出現。先呼叫 line_status 核對再處理；須用戶授權的動作不自行執行：',
    ...listed.map(item => `- ${item.text}`),
    ...(rest > 0 ? [`另有 ${rest} 項，下一則訊息再列`] : []),
  ].join('\n')
}

export type WakeDecision = 'wake' | 'nothing' | 'too-new' | 'interval' | 'not-idle'

/** 喚醒判定，依序：有未送項、有項目滿 WAKE_AFTER_MS、距上次喚醒滿 WAKE_INTERVAL_MS、session 為 idle。 */
export function shouldWake(state: MasterNoticeState, nowMs: number, sessionStatus: string): WakeDecision {
  const pending = pendingNotices(state)
  if (pending.length === 0) return 'nothing'
  if (!pending.some(item => nowMs - (state.firstSeenAt[item.key] ?? nowMs) >= WAKE_AFTER_MS)) return 'too-new'
  if (state.lastWakeAt !== null && nowMs - state.lastWakeAt < WAKE_INTERVAL_MS) return 'interval'
  return sessionStatus === 'idle' ? 'wake' : 'not-idle'
}

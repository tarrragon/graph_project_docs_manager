// todoStale.ts 的測試：開線待辦缺命令、待 clear／待 compact 而無待辦、compact 待辦已完成，以及首次看到時間與併入過期項。

import { describe, expect, test } from 'claude-code/testing'

import { formatLineStatus, lineStatusReport } from '../hooks/continuity'
import { compactTodoStale, contextTodoStale, openTodoStale, reconcileTodoSeen, todoSeenKey } from '../hooks/todoStale'
import type { TodoStaleInput } from '../hooks/todoStale'
import type { ContextUsageRecord, SessionState } from '../types'
import { NOW_MS } from './paneHarness'

const FULL = `開一個 session 接 L8。在哪裡：專案根目錄的新終端機。命令：claude -n 拆檔 --autocompact 400k --settings '{"autoCompactEnabled":true}' 時機：隨時。做完：不用回報`
const SID = 'aaaaaaaa-0000-4000-8000-000000000000'
const session = (over: Partial<SessionState> = {}): SessionState =>
  ({ pid: 1, name: '看板', sessionId: SID, status: 'idle', waitingFor: null, statusUpdatedAt: NOW_MS, cwd: '/repo', ...over }) as SessionState
const usage = (over: Partial<ContextUsageRecord> = {}): ContextUsageRecord => ({
  sessionId: SID, phase: null, tokens: 1, window: 1_000_000, percent: 50, compactWindow: 1_000_000, compactPercent: 50, autoCompactThreshold: null, measuredAt: NOW_MS, ...over,
})
const input = (over: Partial<TodoStaleInput> = {}): TodoStaleInput => ({
  lanes: [{ lane: 7, session: '看板', queue: '100' }], todos: [], sessions: [session()], tickets: [], log: [], prefix: '0.5.0-W1-', usages: { [SID]: usage() }, nowMs: NOW_MS, seenAt: {}, ...over,
})
const IN_PROGRESS = [{ id: '0.5.0-W1-100', status: 'in_progress', title: null, waiting: null, holding: null }]

describe('openTodoStale', () => {
  const details = (item: string, key = 'L8-開線') => openTodoStale([{ key, item }]).map(s => s.detail)

  test('命令齊全不列；缺任一段列出缺的那段', () => {
    expect(details(FULL)).toEqual([])
    expect(details('以下列命令另開 session，開好後告訴主控')[0]).toContain('缺 claude -n <線名>、--autocompact 400k、"autoCompactEnabled":true')
    expect(details(FULL.replace(' --autocompact 400k', ''))[0]).toContain('缺 --autocompact 400k；')
    expect(details(FULL.replace('400k', '4000k'))[0]).toContain('缺 --autocompact 400k；')
    expect(details(FULL.replace('true', 'false'))[0]).toContain('缺 "autoCompactEnabled":true；')
  })

  test('關閉類與沒有線號的鍵不判', () => {
    expect(details('關閉', 'L8-關閉')).toEqual([])
    expect(details('授權', 'sync-push')).toEqual([])
  })
})

describe('contextTodoStale', () => {
  test('待 clear、待 compact 而無待辦時列出', () => {
    expect(contextTodoStale(input()).map(s => s.detail)[0]).toContain('待 clear')
    expect(contextTodoStale(input({ tickets: IN_PROGRESS })).map(s => s.detail)[0]).toContain('待 compact')
  })

  test('有指名的待辦、busy、剛 compact 完、收線、用量未達門檻時不列', () => {
    expect(contextTodoStale(input({ todos: [{ key: 'L7-關閉', item: 'x' }] }))).toEqual([])
    expect(contextTodoStale(input({ todos: [{ key: 'z', item: '在 看板 執行 /clear' }] }))).toEqual([])
    expect(contextTodoStale(input({ todos: [{ key: 'L70-關閉', item: 'x' }] }))).toHaveLength(1)
    expect(contextTodoStale(input({ sessions: [session({ status: 'busy' })] }))).toEqual([])
    const done = usage({ phase: { kind: 'compacted', source: 'compact', at: NOW_MS } })
    expect(contextTodoStale(input({ usages: { [SID]: done } }))).toEqual([])
    expect(contextTodoStale(input({ lanes: [{ lane: 7, session: '看板', queue: '（無）' }] }))).toEqual([])
    expect(contextTodoStale(input({ usages: { [SID]: usage({ percent: 10 }) } }))).toEqual([])
  })

  test('開了自動壓縮的線不判待 compact，待 clear 照判', () => {
    const auto = { [SID]: usage({ autoCompactThreshold: 400_000 }) }
    expect(contextTodoStale(input({ usages: auto, tickets: IN_PROGRESS }))).toEqual([])
    expect(contextTodoStale(input({ usages: auto }))).toHaveLength(1)
  })
})

describe('compactTodoStale 與首次看到時間', () => {
  const todo = { key: 'L7-compact', item: '壓縮。命令：/compact 時機：隨時。' }
  /** 來源紀錄的時間為本地時間字串。 */
  const at = (ms: number) => new Date(ms - new Date(ms).getTimezoneOffset() * 60_000).toISOString().slice(0, 19)
  const log = (ms: number, source = 'compact', sessionPrefix = 'aaaaaaaa') => [{ time: at(ms), source, sessionPrefix }]
  const seenAt = { [todoSeenKey(todo)]: NOW_MS }
  const later = NOW_MS + 60_000

  test('首次看到之後有 compact 紀錄才列', () => {
    expect(compactTodoStale(input({ todos: [todo], seenAt, log: log(later) }))[0]?.detail).toContain('寫完成行')
    expect(compactTodoStale(input({ todos: [todo], seenAt, log: log(NOW_MS - 60_000) }))).toEqual([])
    expect(compactTodoStale(input({ todos: [todo], seenAt, log: log(later, 'clear') }))).toEqual([])
    expect(compactTodoStale(input({ todos: [todo], seenAt, log: log(later, 'compact', 'bbbbbbbb') }))).toEqual([])
    expect(compactTodoStale(input({ todos: [todo], seenAt: {}, log: log(later) }))).toEqual([])
    expect(compactTodoStale(input({ todos: [{ key: 'L7-關閉', item: 'x' }], seenAt, log: log(later) }))).toEqual([])
  })

  test('reconcileTodoSeen：保留舊時間、移除已完成、改寫事項重新計時、不變時回原物件', () => {
    const first = reconcileTodoSeen({}, [todo], 1)
    expect(reconcileTodoSeen(first, [todo], 2)).toBe(first)
    expect(reconcileTodoSeen(first, [{ ...todo, item: 'y' }], 2)).toEqual({ 'L7-compact｜y': 2 })
    expect(reconcileTodoSeen(first, [], 2)).toEqual({})
  })

  test('併入 lineStatusReport 與輸出文字', () => {
    const base = input({ todos: [todo, { key: 'L8-開線', item: '開' }], log: log(later) })
    const report = lineStatusReport({ ...base, context: { usages: base.usages, failures: {}, nowMs: NOW_MS }, todoSeenAt: seenAt })
    const text = formatLineStatus(report, { coordinationTicket: 'c', readAt: 't' })
    expect(text).toContain('- L8 開線待辦缺命令：')
    expect(text).toContain('- L7 compact 待辦已完成：')
  })
})

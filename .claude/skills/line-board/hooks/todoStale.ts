// 用戶待辦的過期項：開線待辦缺命令、待 clear／待 compact 的線沒有待辦、要用戶 compact 的待辦其實已完成。
// 由 continuity.ts 的 lineStatusReport 併入過期項；欄位名稱與開線命令的權威是 multi-session-orchestration 的
// references/line-continuity.md〈用戶待辦〉與 §5〈開線命令〉。不碰 $（無檔案、無行程），讓 *.test.ts 能直接驗證。

import type { ContextUsageRecord, LaneLine, SessionState, SourceLogEntry, StaleItem, TicketStatus, UserTodo } from '../types'
import { laneContextFacts } from './contextJudge'
import { endedForm, parseQueue } from './lanes'
import { findSessionByName } from './sessions'
import { formatTime } from './shared'
import { todoKeyKind, todoKeyLane } from './verdict'

/** 開線待辦的命令必須含的三段；label 為缺少時寫進過期項的文字。 */
const OPEN_COMMAND_PARTS: readonly { label: string; pattern: RegExp }[] = [
  { label: 'claude -n <線名>', pattern: /claude\s+-n\s+\S/ },
  { label: '--autocompact 400k', pattern: /--autocompact\s+400k(?![0-9A-Za-z])/ },
  { label: '"autoCompactEnabled":true', pattern: /"autoCompactEnabled"\s*:\s*true/ },
]

/** session 檔的閒置狀態：線停在交接點時才需要用戶動手。 */
const IDLE_STATUS = 'idle'
/** 來源紀錄的 session id 前綴長度。 */
const SESSION_PREFIX_LENGTH = 8

/** 各待辦第一次被看到的時間（毫秒）；鍵為 todoSeenKey。 */
export type TodoSeenAt = Readonly<Record<string, number>>

/** 鍵與事項全文合成的識別：同一個鍵改寫事項後視為新的待辦，重新計時。 */
export function todoSeenKey(todo: UserTodo): string {
  return `${todo.key ?? ''}｜${todo.item}`
}

/** 新出現的待辦記 nowMs，仍在的保留原時間，已完成的移除；沒有變動時回傳原物件。 */
export function reconcileTodoSeen(seen: TodoSeenAt, todos: readonly UserTodo[], nowMs: number): TodoSeenAt {
  const keys = todos.map(todoSeenKey)
  const isSame = keys.length === Object.keys(seen).length && keys.every(key => seen[key] !== undefined)
  return isSame ? seen : Object.fromEntries(keys.map(key => [key, seen[key] ?? nowMs]))
}

type LaneTodo = { lane: number; key: string; item: string }

/** 鍵以 `L<n>-` 開頭的待辦；其他待辦不屬任何線，不判。 */
function laneTodos(todos: readonly UserTodo[]): LaneTodo[] {
  return todos.flatMap(todo => {
    const lane = todoKeyLane(todo.key)
    return lane === null || todo.key === null ? [] : [{ lane, key: todo.key, item: todo.item }]
  })
}

/** 開線待辦的事項缺開線命令的任一段。 */
export function openTodoStale(todos: readonly UserTodo[]): StaleItem[] {
  return laneTodos(todos).flatMap(({ lane, key, item }) => {
    if (todoKeyKind(key) !== 'open') return []
    const missing = OPEN_COMMAND_PARTS.filter(part => !part.pattern.test(item)).map(part => part.label)
    if (missing.length === 0) return []
    const detail = `待辦「${key}」缺 ${missing.join('、')}；完整命令要寫在待辦行同一行，寫法見 line-continuity.md §5〈開線命令〉`
    return [{ lane, kind: 'open-todo-command' as const, detail }]
  })
}

/** 讀好的一輪資料中，判用戶待辦過期項所需的部分。 */
export type TodoStaleInput = {
  lanes: readonly LaneLine[]
  todos: readonly UserTodo[]
  sessions: readonly SessionState[]
  tickets: readonly TicketStatus[]
  log: readonly SourceLogEntry[]
  prefix: string
  usages: Readonly<Record<string, ContextUsageRecord>>
  nowMs: number
  seenAt: TodoSeenAt
}

/**
 * 待 clear 或待 compact 的線已停下（idle），而協調票沒有指名該線的待辦。指名：鍵以 `L<n>-` 開頭，或事項含該 session 名稱。
 * 開了自動壓縮的線不判待 compact：它會自己壓縮，不需要用戶動手。
 */
export function contextTodoStale(input: TodoStaleInput): StaleItem[] {
  return input.lanes.flatMap(line => {
    const { lane, session: name } = line
    if (name === null || endedForm(line.queue) !== null) return []
    if (findSessionByName(input.sessions, name)?.status !== IDLE_STATUS) return []
    const { mark, record } = laneContextFacts({ ...input, sessionName: name, tokens: parseQueue(line.queue, input.prefix) })
    if (mark === null || (mark === 'compact' && record?.autoCompactThreshold != null)) return []
    const isNamed = input.todos.some(todo => todoKeyLane(todo.key) === lane || todo.item.includes(name))
    if (isNamed) return []
    const detail = `「${name}」待 ${mark} 且已停下，協調票沒有指名這條線的用戶待辦，用戶看不到要做什麼`
    return [{ lane, kind: 'context-todo-missing' as const, detail }]
  })
}

/** 要用戶 compact 的待辦：鍵含 compact，或事項含 /compact。 */
const isCompactTodo = (todo: LaneTodo): boolean => /compact/i.test(todo.key) || todo.item.includes('/compact')

/** 要用戶 compact 某條線的待辦，該線 session 在第一次看到待辦之後已有 compact 紀錄。 */
export function compactTodoStale(input: TodoStaleInput): StaleItem[] {
  return laneTodos(input.todos).filter(isCompactTodo).flatMap(todo => {
    const seen = input.seenAt[todoSeenKey(todo)]
    const name = input.lanes.find(line => line.lane === todo.lane)?.session ?? null
    const sessionId = name === null ? null : (findSessionByName(input.sessions, name)?.sessionId ?? null)
    if (seen === undefined || sessionId === null) return []
    const prefix = sessionId.slice(0, SESSION_PREFIX_LENGTH)
    const done = input.log.find(entry => entry.source === 'compact' && entry.sessionPrefix === prefix && Date.parse(entry.time) > seen)
    if (done === undefined) return []
    const detail = `待辦「${todo.key}」要的 compact 已在 ${done.time} 完成（首次看到待辦 ${formatTime(new Date(seen))}）；寫完成行，不要再請用戶執行`
    return [{ lane: todo.lane, kind: 'compact-todo-done' as const, detail }]
  })
}

// 主控狀態提示端到端：prompt.submit 附加、定時刷新喚醒、紀錄檔。
import { describe, expect, test } from 'claude-code/testing'

import { sessionJson } from './fixtures'
import { COORDINATION_TICKET_FILE, NOW_MS, PANE_TEST_TIMEOUT_MS, SESSIONS, startBoard } from './paneHarness'
import type { Stub } from './paneHarness'

const PERIODIC_FILE = '/repo/.claude/logs/merge-gate-periodic.json'
const LOG_FILE = '/repo/.claude/hook-logs/line-board/master-notice.log'
const BLOCKED = JSON.stringify({ blocked: { 'skill:skill-sync': { since: '2026-12-26T23:25:52', culprit: null, ticket: null } } })
const MINUTE = 60_000
const OPTIONS = { timeoutMs: PANE_TEST_TIMEOUT_MS }
/**
 * 分鐘級推進虛擬時鐘的測試用：每 30 秒一次的刷新逐次執行，耗時隨機器負載增加。
 * 實測推進 45 分鐘以上時，最慢一例在負載約 39 至 43 時 13 至 14 秒，負載 60 以上超過 15 秒。
 * 逾時只防卡死，不把關效能。
 */
const CLOCK_OPTIONS = { timeoutMs: 60_000 }

/** 一條無人持有的線：會產生一個過期項。 */
const ORPHAN_QUEUE = '**L7 現行佇列**（nobody）：351'
/** 已收線：沒有任何過期項。 */
const ENDED_QUEUE = '**L7 現行佇列**（nobody）：（無）'

type StartOptions = {
  name?: string
  status?: string
  periodic?: string
  queue?: string
  isUnconfigured?: boolean
  /** 前幾次送出回 drop。 */
  dropCount?: number
}

async function start($: any, on: any, options: StartOptions = {}) {
  const { name = '主控', status = 'busy', queue = ORPHAN_QUEUE } = options
  const files: Record<string, string> = {
    [`/repo/${COORDINATION_TICKET_FILE}`]: `---\nstatus: in_progress\n---\n## Solution\n${queue}\n`,
    [`${SESSIONS}/201.json`]: sessionJson({ pid: 201, name, cwd: '/repo', status, statusUpdatedAt: NOW_MS, sessionId: 'sid-201' }),
  }
  if (options.periodic !== undefined) files[PERIODIC_FILE] = options.periodic
  const submitted: { text: string; context?: readonly string[] }[] = []
  let dropsLeft = options.dropCount ?? 0
  on('session.id', () => ({ value: 'sid-201' }))
  on('fs.exists', (_$: any, e: any) => ({ value: files[e.path] !== undefined }))
  on('fs.write', (_$: any, e: any) => {
    files[e.path] = e.text
    return { value: undefined }
  })
  on('prompt.submit', (_$: any, e: any) => {
    submitted.push({ text: e.text, context: e.context })
    if (dropsLeft > 0) {
      dropsLeft -= 1
      return { drop: '測試拒收' }
    }
    return { text: e.text, context: e.context }
  })
  const stub: Stub = { files, sessionEntries: ['201.json'], sessionRoot: '/repo' }
  if (options.isUnconfigured) stub.projectConfig = null
  const board = await startBoard($, on, stub)
  const say = (text: string) => $.prompt.submit({ text, wait: false, origin: { kind: 'composer' } })
  const contextOf = (index: number): string => (submitted[index]?.context ?? []).join('\n')
  return { ...board, stub, submitted, say, contextOf, log: () => files[LOG_FILE] ?? '' }
}

const countOf = (text: string, part: string): number => text.split(part).length - 1

describe('主控狀態提示：附加', () => {
  test('附加過期項與暫停套件，第二則不再附', OPTIONS, async ($, on) => {
    const s = await start($, on, { periodic: BLOCKED })
    await s.say('a')
    await s.say('b')
    expect(s.contextOf(0)).toContain('L7 無人持有')
    expect(s.contextOf(0)).toContain('定期全套件暫停 skill:skill-sync')
    expect(s.contextOf(1)).toBe('')
    expect(s.log()).toContain('channel=context\tkeys=stale:orphan:L7,blocked:skill:skill-sync:2026-12-26T23:25:52\tchars=')
    expect(s.log()).toContain('session=sid-201')
    await s.ui.unmount()
  })

  test('對照：非主控有過期項時不附加也不喚醒', CLOCK_OPTIONS, async ($, on) => {
    const s = await start($, on, { name: '看板工具', status: 'idle', periodic: BLOCKED })
    await s.say('a')
    await s.clock.advance(12 * MINUTE)
    expect(s.submitted).toHaveLength(1)
    expect(s.contextOf(0)).toBe('')
    expect(countOf(s.log(), 'reason=not-coordinator')).toBe(1)
    await s.ui.unmount()
  })

  test('沒有項目時不附加不喚醒，狀態檔不存在不列出', CLOCK_OPTIONS, async ($, on) => {
    const s = await start($, on, { status: 'idle', queue: ENDED_QUEUE })
    await s.say('a')
    await s.clock.advance(12 * MINUTE)
    expect(s.submitted).toHaveLength(1)
    expect(s.contextOf(0)).toBe('')
    expect(countOf(s.log(), 'reason=nothing')).toBe(1)
    await s.ui.unmount()
  })

  test('slash command 不附加，留給下一則', OPTIONS, async ($, on) => {
    const s = await start($, on)
    await $.prompt.submit({ text: '/board', wait: false, origin: { kind: 'composer' }, command: { name: 'board', args: '' } } as any)
    await s.say('a')
    expect(s.contextOf(0)).toBe('')
    expect(s.contextOf(1)).toContain('L7 無人持有')
    await s.ui.unmount()
  })

  test('送出被 drop 時還原為未送', OPTIONS, async ($, on) => {
    const s = await start($, on, { dropCount: 1 })
    await s.say('a')
    await s.say('b')
    expect(s.contextOf(1)).toContain('L7 無人持有')
    expect(s.log()).toContain('step=dropped\treason=測試拒收')
    expect(countOf(s.log(), 'channel=context')).toBe(1)
    await s.ui.unmount()
  })

  test('啟動時沒有協調票、之後才建立：收到訊息後開始提示', OPTIONS, async ($, on) => {
    const s = await start($, on, { isUnconfigured: true })
    await s.say('a')
    s.stub.projectConfig = undefined
    await s.say('b')
    await s.clock.advance(1)
    await s.say('c')
    expect(s.contextOf(0)).toBe('')
    expect([s.contextOf(1), s.contextOf(2)].join('')).toContain('L7 無人持有')
    await s.ui.unmount()
  })
})

describe('主控狀態提示：喚醒', () => {
  test('滿 10 分鐘且 idle 喚醒一次，狀態檔損壞寫明讀不到', CLOCK_OPTIONS, async ($, on) => {
    const s = await start($, on, { status: 'idle', periodic: '{bad' })
    await s.clock.advance(9 * MINUTE)
    expect(s.submitted).toHaveLength(0)
    await s.clock.advance(2 * MINUTE)
    expect(s.submitted).toHaveLength(1)
    expect(s.submitted[0]?.text).toContain('[主控狀態提示]')
    expect(s.submitted[0]?.text).toContain('定期全套件狀態檔讀不到：JSON 無效')
    await s.clock.advance(31 * MINUTE)
    expect(s.submitted).toHaveLength(1)
    expect(s.log()).toContain('channel=wake\tkeys=stale:orphan:L7,periodic-unreadable\tchars=')
    expect(countOf(s.log(), 'reason=too-new')).toBe(1)
    await s.ui.unmount()
  })

  test('新項目在上次喚醒 30 分鐘內不再喚醒', CLOCK_OPTIONS, async ($, on) => {
    const s = await start($, on, { status: 'idle' })
    await s.clock.advance(11 * MINUTE)
    expect(s.submitted).toHaveLength(1)
    s.stub.files[PERIODIC_FILE] = BLOCKED
    await s.clock.advance(25 * MINUTE)
    expect(s.submitted).toHaveLength(1)
    expect(s.log()).toContain('reason=interval')
    await s.clock.advance(10 * MINUTE)
    expect(s.submitted).toHaveLength(2)
    await s.ui.unmount()
  })

  test('busy 時不喚醒', CLOCK_OPTIONS, async ($, on) => {
    const s = await start($, on)
    await s.clock.advance(12 * MINUTE)
    expect(s.submitted).toHaveLength(0)
    expect(s.log()).toContain('reason=not-idle')
    await s.ui.unmount()
  })

  test('喚醒被 drop 時還原，下一則訊息再附', CLOCK_OPTIONS, async ($, on) => {
    const s = await start($, on, { status: 'idle', dropCount: 1 })
    await s.clock.advance(11 * MINUTE)
    await s.say('a')
    expect(s.contextOf(1)).toContain('L7 無人持有')
    expect(s.log()).toContain('step=dropped')
    await s.ui.unmount()
  })
})

// Pane 的「用戶待辦」群組端到端：U1（協調票的用戶待辦行）與 U2（各線等用戶）都經看板列出、完成項不列、
// 群組位在各線群組之上、S2 以洋紅粗體顯示、沒有任何一項時為一行「用戶待辦：無」、協調票讀不到時不畫。
// 待辦行解析與顯示列的純函式在 userTodos.test.ts。
// 每個 test 以 { timeoutMs: PANE_TEST_TIMEOUT_MS } 設逾時，數值與依據見 paneHarness.ts 的 PANE_TEST_TIMEOUT_MS。

import { describe, expect, test } from 'claude-code/testing'

import { TICKET_349, sessionJson } from './fixtures'
import { groupToggleKey, laneGroupId } from '../hooks/layout'
import { MERGE_LOG_PATH } from '../hooks/mergeGate'
import { ticketFileCandidates } from '../hooks/shared'
import { USER_TODOS_GROUP_ID } from '../hooks/userTodos'
import { COORDINATION_TICKET, NOW_MS, PANE_TEST_TIMEOUT_MS, SESSIONS, childrenOf, sessionStub, startBoard, textsOf } from './paneHarness'

const COORDINATION_TICKET_FILE = ticketFileCandidates(COORDINATION_TICKET)[0] ?? ''
/** 佇列票 337.3（L13 的佇列）的票檔路徑。 */
const TICKET_337_3_FILE = ticketFileCandidates('0.5.0-W1-337.3')[0] ?? ''

/** 在 TICKET_349 的 Solution 段末尾（`## Test Results` 之前）加上 lines。 */
const withSolutionLines = (lines: readonly string[]): string => TICKET_349.replace('## Test Results', `${lines.join('\n')}\n## Test Results`)

describe('Pane：用戶待辦', () => {
  test('U1 與 U2（S1、S2、S3 各一）都列出（U1 在前），完成的待辦不列；S2 洋紅粗體、其他不上色；群組位在各線群組之上', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    // L9 改寫一行帶「等用戶」註記的佇列行（S3）；其 session -3e 的 pid 已結束，不會另有 S2
    const coordination = withSolutionLines([
      '**L9 現行佇列**（graph-project-docs-manager-3e）：356（等用戶裁定）',
      '**用戶待辦**（560）：裁定標注',
      '**用戶待辦**：開 L44 session',
      '**用戶待辦**（562）：已處理的事項',
      '**用戶待辦完成**（562）：用戶已處理',
    ])
    const ticket337 = '---\nstatus: in_progress\n---\n## Solution\n**等用戶**：實測 --debug\n'
    const { ui } = await startBoard(
      $,
      on,
      sessionStub({ [`/repo/${COORDINATION_TICKET_FILE}`]: coordination, [`/repo/${TICKET_337_3_FILE}`]: ticket337 }),
    )
    const header = await ui.find({ type: 'Button', key: groupToggleKey(USER_TODOS_GROUP_ID) })
    expect(header?.text).toBe('▾ 用戶待辦（5）')
    const expected = [
      '裁定標注｜560',
      '開 L44 session｜主控',
      '等用戶裁定｜L9 356（S3）',
      '實測 --debug｜L13 337.3（S1）',
      'input needed｜L13（S2）',
    ]
    const rows = await ui.findAll({ type: 'Text', text: /｜(560|主控|L\d+)/ })
    expect(rows.map(row => row.text)).toEqual(expected)
    expect(rows.map(row => [row.props.color, row.props.bold ?? false])).toEqual([
      [undefined, false],
      [undefined, false],
      [undefined, false],
      [undefined, false],
      ['magenta', true],
    ])
    expect(await ui.find({ type: 'Text', text: /已處理的事項/ })).toBeUndefined()
    // 用戶待辦群組排在第一個線群組之前
    const drawn = JSON.stringify(await ui.drawn())
    const lane7 = await ui.find({ type: 'Button', key: groupToggleKey(laneGroupId(7)) })
    expect(drawn.indexOf('用戶待辦（5）')).toBeGreaterThanOrEqual(0)
    expect(drawn.indexOf('用戶待辦（5）')).toBeLessThan(drawn.indexOf(lane7?.text ?? '\u0000'))
    await ui.unmount()
  })

  test('項與項之間空一行，含欄位的項各欄分行縮排', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    const command = `claude -n 拆檔 --autocompact 400k --settings '{"autoCompactEnabled":true}'`
    const coordination = withSolutionLines([
      '**用戶待辦**（560）：裁定標注',
      `**用戶待辦**（L88-開線）：開一個 session 接 L88。在哪裡：專案根目錄的新終端機。命令：${command} 時機：隨時。做完：不用回報`,
    ])
    const { ui } = await startBoard($, on, sessionStub({ [`/repo/${COORDINATION_TICKET_FILE}`]: coordination }))
    const texts = textsOf(childrenOf(await ui.drawn()))
    const from = texts.indexOf('裁定標注｜560')
    expect(texts.slice(from, from + 7)).toEqual([
      '裁定標注｜560',
      ' ',
      '開一個 session 接 L88｜L88-開線',
      '  在哪裡：專案根目錄的新終端機',
      `  命令：${command}`,
      '  時機：隨時',
      '  做完：不用回報',
    ])
    await ui.unmount()
  })

  /** L7 有一則 compact 待辦、session 閒置的檔案組；回傳的 files 可在看板開啟後再加來源紀錄。 */
  const compactTodoFiles = (): Record<string, string> => ({
    [`/repo/${COORDINATION_TICKET_FILE}`]:
      '---\nstatus: in_progress\n---\n## Solution\n**L7 現行佇列**（看板）：351\n**用戶待辦**（L7-compact）：壓縮。命令：/compact 時機：隨時。\n',
    [`${SESSIONS}/1.json`]: sessionJson({ pid: 1, name: '看板', status: 'idle', cwd: '/repo', sessionId: 'aaaaaaaa-1', statusUpdatedAt: NOW_MS }),
  })
  const DIAGNOSTIC_LOG = '/repo/.claude/hook-logs/session-source-diagnostic/diagnostic.log'
  /** 看板開啟 20 秒後的一筆 compact 來源紀錄（本地時間字串）。 */
  const compactLogLine = (): string => {
    const later = new Date(NOW_MS + 20_000)
    const local = new Date(later.getTime() - later.getTimezoneOffset() * 60_000).toISOString().slice(0, 19)
    return `[${local}] source=compact session_id=aaaaaaaa\n`
  }

  test('看板開著、之後來源紀錄才出現 compact，line_status 列出 compact 待辦已完成', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    const files = compactTodoFiles()
    const { ui, clock } = await startBoard($, on, { files, sessionEntries: ['1.json'], sessionRoot: '/repo' })
    const lineStatus = async () => JSON.stringify(await $.tool.call({ tool: 'mcp__line-board__line_status', input: {} }))
    expect(await lineStatus()).not.toContain('compact 待辦已完成')
    files[DIAGNOSTIC_LOG] = compactLogLine()
    await clock.advance(31_000)
    expect(await lineStatus()).toContain('L7 compact 待辦已完成')
    await ui.unmount()
  })

  test('首次看到時間由看板刷新記下：compact 之前沒呼叫過 line_status 也列出', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    const files = compactTodoFiles()
    const { ui, clock } = await startBoard($, on, { files, sessionEntries: ['1.json'], sessionRoot: '/repo' })
    files[DIAGNOSTIC_LOG] = compactLogLine()
    await clock.advance(31_000)
    expect(JSON.stringify(await $.tool.call({ tool: 'mcp__line-board__line_status', input: {} }))).toContain('L7 compact 待辦已完成')
    await ui.unmount()
  })

  test('按下標題列收合後不畫各項，標題列仍顯示計數', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    const coordination = withSolutionLines(['**用戶待辦**（560）：裁定標注'])
    const { ui } = await startBoard($, on, sessionStub({ [`/repo/${COORDINATION_TICKET_FILE}`]: coordination }))
    await ui.press({ key: groupToggleKey(USER_TODOS_GROUP_ID) })
    // 計數 2 = 這一行 U1，加上 sessionStub 中 L13 的 session（-1b）為 waiting 的 S2
    expect((await ui.find({ type: 'Button', key: groupToggleKey(USER_TODOS_GROUP_ID) }))?.text).toBe('▸ 用戶待辦（2）')
    expect(await ui.find({ type: 'Text', text: '裁定標注｜560' })).toBeUndefined()
    await ui.unmount()
  })

  test('沒有待辦行也沒有線在等用戶時為一行「用戶待辦：無」，不畫群組', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    const coordination = '---\nstatus: in_progress\n---\n## Solution\n**L7 現行佇列**（nobody）：351\n**用戶待辦**（1）：x\n**用戶待辦完成**（1）：y\n'
    const { ui } = await startBoard($, on, sessionStub({ [`/repo/${COORDINATION_TICKET_FILE}`]: coordination }))
    expect(await ui.find({ type: 'Text', text: /^用戶待辦：無$/ })).toBeDefined()
    expect(await ui.find({ type: 'Button', key: groupToggleKey(USER_TODOS_GROUP_ID) })).toBeUndefined()
    await ui.unmount()
  })

  test('session 狀態讀不到且沒有其他項目時，不寫「無」，改註明 S2 未判', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    const coordination = '---\nstatus: in_progress\n---\n## Solution\n**L7 現行佇列**（nobody）：351\n'
    const { ui } = await startBoard($, on, { files: { [`/repo/${COORDINATION_TICKET_FILE}`]: coordination } })
    expect(await ui.find({ type: 'Text', text: /^用戶待辦：無$/ })).toBeUndefined()
    expect(await ui.find({ type: 'Text', text: /^用戶待辦：無（session 狀態讀不到，S2 未判）$/ })).toBeDefined()
    await ui.unmount()
  })

  test('協調票讀不到時不畫用戶待辦（不寫「無」）', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    const { ui } = await startBoard($, on, { files: { [`/repo/${MERGE_LOG_PATH}`]: '' }, sessionEntries: [] })
    expect(await ui.find({ type: 'Text', text: /^解析失敗：協調票讀不到/ })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /^用戶待辦/ })).toBeUndefined()
    expect(await ui.find({ type: 'Button', key: groupToggleKey(USER_TODOS_GROUP_ID) })).toBeUndefined()
    await ui.unmount()
  })
})

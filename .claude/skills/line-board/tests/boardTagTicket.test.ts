// Pane 在協調票為新格式票號（`<標籤>-<流水號>`）時的端到端：佇列與各票狀態、用戶待辦、票檔位置由協調票解析 CLI 的 --locate 查；
// 對照：協調票與佇列都是舊格式時不執行 --locate；找不到協調票票檔時顯示解析失敗，不當成沒有佇列。
// 每個 test 以 { timeoutMs: PANE_TEST_TIMEOUT_MS } 設逾時，數值與依據見 paneHarness.ts 的 PANE_TEST_TIMEOUT_MS。

import { describe, expect, test } from 'claude-code/testing'

import { TICKET_349, ticketFile } from './fixtures'
import { groupToggleKey, laneGroupId } from '../hooks/layout'
import { laneDetailId } from '../hooks/queueView'
import { COORDINATION_TICKET_FILE, PANE_TEST_TIMEOUT_MS, TICKET_FOLDER, cliOk, startBoard } from './paneHarness'

const TAG_COORDINATION_TICKET = 'K7M-0042'
/** 新格式票檔所在目錄：版本與舊格式票不同，票號推不出來。 */
const TAG_FOLDER = 'docs/work-logs/v0/v0.6/v0.6.0/tickets'

const COORDINATION_TEXT = [
  '---',
  'status: in_progress',
  '---',
  '## Solution',
  '**L7 現行佇列**（看板）：0043 → 0.5.0-W1-351 ∥ 0044',
  '**用戶待辦**（560）：裁定標注',
  '',
].join('\n')

describe('Pane：新格式協調票', () => {
  test('佇列列出各票狀態（找不到票檔的為 unknown）與用戶待辦；--locate 對協調票與佇列各執行一次，佇列的舊格式票號也查', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    const { ui, locateCalls } = await startBoard($, on, {
      projectConfig: cliOk(TAG_COORDINATION_TICKET),
      located: {
        [TAG_COORDINATION_TICKET]: `${TAG_FOLDER}/K7M-0042.md`,
        'K7M-0043': `${TAG_FOLDER}/K7M-0043.md`,
      },
      files: {
        [`/repo/${TAG_FOLDER}/K7M-0042.md`]: COORDINATION_TEXT,
        [`/repo/${TAG_FOLDER}/K7M-0043.md`]: ticketFile('in_progress'),
        [`/repo/${TICKET_FOLDER}/0.5.0-W1-351.md`]: ticketFile('pending'),
      },
    })
    await ui.press({ key: groupToggleKey(laneGroupId(7)) })
    const queue = await ui.find({ type: 'Text', text: /^排隊：/ })
    expect(queue?.text).toBe('排隊：0043〔in_progress〕 → 0.5.0-W1-351〔pending〕 ∥ 0044〔unknown〕')
    expect(await ui.find({ type: 'Text', text: /^裁定標注｜560$/ })).toBeDefined()
    expect(locateCalls).toEqual([[TAG_COORDINATION_TICKET], ['K7M-0043', '0.5.0-W1-351', 'K7M-0044']])
    await ui.unmount()
  })

  test('搬到其他版本目錄的舊格式票：依 --locate 的路徑讀出狀態與標題，不顯示 unknown', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    const { ui } = await startBoard($, on, {
      projectConfig: cliOk(TAG_COORDINATION_TICKET),
      located: {
        [TAG_COORDINATION_TICKET]: `${TAG_FOLDER}/K7M-0042.md`,
        'K7M-0043': `${TAG_FOLDER}/K7M-0043.md`,
        '0.5.0-W1-351': `${TAG_FOLDER}/0.5.0-W1-351.md`,
      },
      files: {
        [`/repo/${TAG_FOLDER}/K7M-0042.md`]: COORDINATION_TEXT,
        [`/repo/${TAG_FOLDER}/K7M-0043.md`]: ticketFile('in_progress'),
        [`/repo/${TAG_FOLDER}/0.5.0-W1-351.md`]: ticketFile('pending', '搬過版本的票'),
      },
    })
    await ui.press({ key: groupToggleKey(laneGroupId(7)) })
    const queue = await ui.find({ type: 'Text', text: /^排隊：/ })
    expect(queue?.text).toBe('排隊：0043〔in_progress〕 → 0.5.0-W1-351〔pending〕 ∥ 0044〔unknown〕')
    await ui.press({ key: groupToggleKey(laneDetailId(laneGroupId(7))) })
    expect(await ui.find({ type: 'Text', text: /^0\.5\.0-W1-351｜pending｜搬過版本的票$/ })).toBeDefined()
    await ui.unmount()
  })

  test('對照：協調票與佇列都是舊格式時不執行 --locate', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    const { ui, locateCalls } = await startBoard($, on, { files: { [`/repo/${COORDINATION_TICKET_FILE}`]: TICKET_349 } })
    expect(await ui.find({ type: 'Button', key: groupToggleKey(laneGroupId(7)) })).toBeDefined()
    expect(locateCalls).toEqual([])
    await ui.unmount()
  })

  test('--locate 找不到協調票票檔時顯示解析失敗並附票號，不顯示「尚無現行佇列行」', { timeoutMs: PANE_TEST_TIMEOUT_MS }, async ($, on) => {
    const { ui } = await startBoard($, on, { projectConfig: cliOk(TAG_COORDINATION_TICKET), files: {} })
    expect(await ui.find({ type: 'Text', text: /^解析失敗：協調票讀不到（K7M-0042：找不到票檔）$/ })).toBeDefined()
    expect(await ui.find({ type: 'Text', text: /尚無現行佇列行/ })).toBeUndefined()
    await ui.unmount()
  })
})

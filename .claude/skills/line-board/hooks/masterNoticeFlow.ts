// 主控狀態提示的流程：持有 $.state 的提示狀態、附加與喚醒的送出、紀錄檔。
// 只有名為主控的 session 會累積項目；純函式在 masterNotice.ts。

import { atom, read, update } from 'claude-code'
import type { EngineInterface } from 'claude-code'

import type { LineStatusReport, MasterNoticeState } from '../types'
import {
  COORDINATOR_SESSION_NAME,
  EMPTY_MASTER_NOTICE,
  MASTER_NOTICE_LOG_PATH,
  NOTICE_MAX_ITEMS,
  RESUME_NOTICE_LOG_MAX_LINES,
  appendCappedLog,
  formatNotice,
  formatTime,
  messageOf,
  noticeItems,
  pendingNotices,
  reconcileNotices,
  shouldWake,
} from './parse'
import { findCheckouts, readPeriodicBlocked, readSessions } from './readers'
import { mainCheckoutForUsage } from './usageWriter'

/** 閒置喚醒的開關：互動實測不通過時改為 false，只保留附加。 */
const IS_MASTER_WAKE_ENABLED = true
const masterNotice = atom({ plugin: 'line-board', key: 'masterNotice' } as const, EMPTY_MASTER_NOTICE as MasterNoticeState)
/** 上一次寫入紀錄檔的不送原因；相同時不重寫。reload 時歸零即可。 */
let lastSkipReason: string | null = null

/** 一次取出的提示：列出的項目鍵與完整文字。 */
export type TakenNotice = { keys: string[]; text: string }

/** 本 session 是否名為主控（以 session 狀態檔中 sessionId 相同的那筆判定）。 */
export async function isMasterSession($: EngineInterface): Promise<boolean> {
  const { checkoutPaths } = await findCheckouts($, await $.session.root())
  const sessions = await readSessions($, checkoutPaths)
  const id = await $.session.id()
  return sessions.kind === 'ok' && sessions.sessions.some(session => session.sessionId === id && session.name === COORDINATOR_SESSION_NAME)
}

/**
 * 看板每輪刷新後呼叫：更新提示項目，符合條件時喚醒主控。
 * report 只在本 session 是主控時呼叫；回 null（協調票或 session 讀不到）時不動已送清單。
 */
export async function refreshMasterNotice(
  $: EngineInterface,
  input: { mainPath: string; own: { name: string; status: string } | null; report: () => Promise<LineStatusReport | null>; nowMs: number },
): Promise<void> {
  try {
    if (input.own === null) return await logSkip($, 'no-session-name')
    if (input.own.name !== COORDINATOR_SESSION_NAME) return await logSkip($, 'not-coordinator')
    const report = await input.report()
    if (report === null) return await logSkip($, 'state-unavailable')
    const items = noticeItems(report, await readPeriodicBlocked($, input.mainPath))
    await update($, masterNotice, state => reconcileNotices(state, items, input.nowMs))
    await wakeIfDue($, input.own.status, input.nowMs)
  } catch (error) {
    await logSkip($, `error：${messageOf(error)}`)
  }
}

/** 判定成立時先記已送與喚醒時間，再送出；送出不等待，不佔住看板刷新。 */
async function wakeIfDue($: EngineInterface, sessionStatus: string, nowMs: number): Promise<void> {
  const decision = shouldWake(await read($, masterNotice), nowMs, sessionStatus)
  if (decision !== 'wake') return logSkip($, decision)
  if (!IS_MASTER_WAKE_ENABLED) return logSkip($, 'wake-disabled')
  const taken = await takeNotice($)
  if (taken === null) return
  await update($, masterNotice, state => ({ ...state, lastWakeAt: nowMs }))
  void submitWake($, taken)
}

/** 以提示文字開一輪；被拒（drop 或例外）時還原為未送。 */
async function submitWake($: EngineInterface, taken: TakenNotice): Promise<void> {
  try {
    const result = await $.prompt.submit({ text: taken.text })
    if (result.drop !== undefined) return await returnNotice($, taken, result.drop)
    await writeLog($, `channel=wake\t${sentFields(taken)}`)
  } catch (error) {
    await returnNotice($, taken, messageOf(error))
  }
}

/** 取出未送項並先記為已送；沒有未送項回 null。 */
export async function takeNotice($: EngineInterface): Promise<TakenNotice | null> {
  const pending = pendingNotices(await read($, masterNotice))
  if (pending.length === 0) return null
  const keys = pending.slice(0, NOTICE_MAX_ITEMS).map(item => item.key)
  await update($, masterNotice, state => ({ ...state, sentKeys: [...new Set([...state.sentKeys, ...keys])] }))
  return { keys, text: formatNotice(pending) }
}

/** 送出被拒：把取出的項目還原為未送，並記原因。 */
export async function returnNotice($: EngineInterface, taken: TakenNotice, reason: string): Promise<void> {
  await update($, masterNotice, state => ({ ...state, sentKeys: state.sentKeys.filter(key => !taken.keys.includes(key)) }))
  await writeLog($, `step=dropped\treason=${reason}`)
}

/** 記一次附加成功。 */
export async function logAttached($: EngineInterface, taken: TakenNotice): Promise<void> {
  await writeLog($, `channel=context\t${sentFields(taken)}`)
}

/** 紀錄行的項目鍵與字數欄位。 */
function sentFields(taken: TakenNotice): string {
  return `keys=${taken.keys.join(',')}\tchars=${taken.text.length}`
}

/** 記一次不送的原因；與上一次相同時不寫。 */
async function logSkip($: EngineInterface, reason: string): Promise<void> {
  if (reason === lastSkipReason) return
  lastSkipReason = reason
  await writeLog($, `step=skipped\treason=${reason}`)
}

/** 寫一行到主 checkout 的紀錄檔（保留最後 RESUME_NOTICE_LOG_MAX_LINES 行）。 */
async function writeLog($: EngineInterface, fields: string): Promise<void> {
  try {
    const path = `${await mainCheckoutForUsage($)}/${MASTER_NOTICE_LOG_PATH}`
    const line = `${formatTime(new Date(await $.clock.now()))}\tsession=${(await $.session.id()).slice(0, 8)}\t${fields.replace(/\r?\n/g, ' ')}`
    const existing = await $.fs.read(path).catch(() => '') // 紀錄檔尚不存在時從空白開始
    await $.fs.write(path, appendCappedLog(existing, line, RESUME_NOTICE_LOG_MAX_LINES))
  } catch (error) {
    $.ui.log(`line-board: 寫主控狀態提示紀錄檔失敗：${messageOf(error)}`, { to: 'debug' })
  }
}

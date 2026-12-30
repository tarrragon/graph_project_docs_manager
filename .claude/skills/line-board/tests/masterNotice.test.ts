import { describe, expect, test } from 'claude-code/testing'

import type { LineStatusReport, MasterNoticeState, NoticeItem } from '../types'
import {
  EMPTY_MASTER_NOTICE,
  formatNotice,
  noticeItems,
  parsePeriodicBlocked,
  pendingNotices,
  reconcileNotices,
  shouldWake,
} from '../hooks/masterNotice'

const MINUTE = 60_000

const item = (n: number): NoticeItem => ({ key: `k${n}`, text: `項目 ${n}` })
const items = (count: number): NoticeItem[] => Array.from({ length: count }, (_, index) => item(index + 1))
const reportWith = (stale: unknown[]): LineStatusReport => ({ stale }) as unknown as LineStatusReport
/** 一項首次出現於 0 毫秒、尚未送出的狀態。 */
const pendingState = (fields: Partial<MasterNoticeState> = {}): MasterNoticeState => ({
  ...reconcileNotices(EMPTY_MASTER_NOTICE, items(1), 0),
  ...fields,
})

describe('parsePeriodicBlocked', () => {
  test('沒有 blocked 欄位為空清單', () => {
    expect(parsePeriodicBlocked('{}')).toEqual({ kind: 'ok', suites: [] })
  })

  test('各套件取 since、culprit、ticket，缺 since 寫時間不明', () => {
    const text = JSON.stringify({ blocked: { b: { culprit: 'abc', ticket: '' }, a: { since: 's', ticket: 't' } } })
    expect(parsePeriodicBlocked(text)).toEqual({
      kind: 'ok',
      suites: [
        { suite: 'a', since: 's', culprit: null, ticket: 't' },
        { suite: 'b', since: '時間不明', culprit: 'abc', ticket: null },
      ],
    })
  })

  test('JSON 無效或 blocked 不是物件回 error', () => {
    expect(parsePeriodicBlocked('{bad').kind).toBe('error')
    expect(parsePeriodicBlocked('{"blocked": []}')).toEqual({ kind: 'error', message: 'blocked 不是物件' })
    expect(parsePeriodicBlocked('[]').kind).toBe('error')
  })
})

describe('noticeItems', () => {
  test('過期項與暫停套件各有穩定的鍵與文字', () => {
    const report = reportWith([{ kind: 'orphan', lane: 7, detail: '說明' }])
    const blocked = { kind: 'ok' as const, suites: [{ suite: 'x', since: 's', culprit: '0123456789abcdef', ticket: null }] }
    expect(noticeItems(report, blocked)).toEqual([
      { key: 'stale:orphan:L7', text: 'L7 無人持有：說明' },
      { key: 'blocked:x:s', text: '定期全套件暫停 x：自 s，定位 0123456789ab，票 未建票' },
    ])
  })

  test('狀態檔讀不到列為一項', () => {
    expect(noticeItems(reportWith([]), { kind: 'error', message: '壞了' })).toEqual([
      { key: 'periodic-unreadable', text: '定期全套件狀態檔讀不到：壞了' },
    ])
  })
})

describe('reconcileNotices 與 pendingNotices', () => {
  test('首次出現時間保留，已送的不再列為未送', () => {
    const sent = { ...pendingState(), sentKeys: ['k1'] }
    const next = reconcileNotices(sent, items(2), 5 * MINUTE)
    expect(next.firstSeenAt).toEqual({ k1: 0, k2: 5 * MINUTE })
    expect(pendingNotices(next)).toEqual([item(2)])
  })

  test('解除後再發生會重新列為未送', () => {
    const sent = { ...pendingState(), sentKeys: ['k1'] }
    const gone = reconcileNotices(sent, [], MINUTE)
    expect(gone.sentKeys).toEqual([])
    expect(gone.firstSeenAt).toEqual({})
    const back = reconcileNotices(gone, items(1), 2 * MINUTE)
    expect(pendingNotices(back)).toEqual([item(1)])
    expect(back.firstSeenAt).toEqual({ k1: 2 * MINUTE })
  })
})

describe('formatNotice', () => {
  test('5 項以內不印另有幾項', () => {
    const text = formatNotice(items(5))
    expect(text.startsWith('[主控狀態提示] ')).toBe(true)
    expect(text).toContain('- 項目 5')
    expect(text).not.toContain('另有')
  })

  test('超過 5 項只列 5 項，其餘留到下一則', () => {
    const text = formatNotice(items(7))
    expect(text).not.toContain('項目 6')
    expect(text).toContain('另有 2 項，下一則訊息再列')
  })
})

describe('shouldWake', () => {
  test('沒有未送項為 nothing', () => {
    expect(shouldWake(pendingState({ sentKeys: ['k1'] }), 20 * MINUTE, 'idle')).toBe('nothing')
  })

  test('未滿 10 分鐘為 too-new', () => {
    expect(shouldWake(pendingState(), 10 * MINUTE - 1, 'idle')).toBe('too-new')
  })

  test('距上次喚醒不足 30 分鐘為 interval，滿 30 分鐘可喚醒', () => {
    const woke = pendingState({ lastWakeAt: 10 * MINUTE })
    expect(shouldWake(woke, 39 * MINUTE, 'idle')).toBe('interval')
    expect(shouldWake(woke, 40 * MINUTE, 'idle')).toBe('wake')
  })

  test('狀態不是 idle 為 not-idle', () => {
    expect(shouldWake(pendingState(), 10 * MINUTE, 'busy')).toBe('not-idle')
  })

  test('滿 10 分鐘且 idle 為 wake', () => {
    expect(shouldWake(pendingState(), 10 * MINUTE, 'idle')).toBe('wake')
  })
})

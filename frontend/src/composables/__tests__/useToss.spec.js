/**
 * The one-tap toss destroys stock, so this spec pins the same wire contract the
 * backend tests pin: whole-lot consume with NO quantity key, the expiry-driven
 * outcome mapping ('expired' vs 'discarded'), the guards that keep the button
 * off finished/empty lots, the in-flight skip, and an undo keyed on
 * consumptionId from the consume response — never eventId.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../api', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), del: vi.fn() },
}))
vi.mock('../../ui', () => ({
  ui: { toast: vi.fn(), error: vi.fn(), success: vi.fn(), info: vi.fn(), dismiss: vi.fn() },
}))

import { api } from '../../api'
import { ui } from '../../ui'
import { useToss } from '../useToss'

const EXPIRED = { id: 7, quantity: 2, finished: false, expiryStatus: 'expired', product: { name: 'Yoghurt' } }
const EXPIRING = { id: 8, quantity: 1, finished: false, expiryStatus: 'expiring', product: { name: 'Milk' } }

const consumeResponse = (consumptionId = 'ce-1') => ({ consumptionId, eventId: 99, finished: true })

/** The Undo action handed to the toast system by the last successful toss. */
const undoAction = () => ui.toast.mock.calls.at(-1)[1].action

beforeEach(() => {
  vi.resetAllMocks()
})

describe('canToss', () => {
  it('hides finished lots and lots with a known empty amount', () => {
    const { canToss } = useToss()
    expect(canToss({ ...EXPIRING, finished: true })).toBe(false)
    expect(canToss({ ...EXPIRING, quantity: 0 })).toBe(false)
    expect(canToss({ ...EXPIRING, quantity: -1 })).toBe(false)
  })

  it('shows presence/unknown-quantity lots (quantity null) — whole-lot consume still applies', () => {
    const { canToss } = useToss()
    expect(canToss({ ...EXPIRING, quantity: null, quantityKind: 'presence' })).toBe(true)
    expect(canToss(EXPIRING)).toBe(true)
    expect(canToss(EXPIRED)).toBe(true)
  })
})

describe('tossLot', () => {
  it('maps an expired row to outcome "expired" and an expiring row to "discarded"', async () => {
    api.post.mockResolvedValue(consumeResponse())
    const { tossLot } = useToss()
    expect((await tossLot(EXPIRED, vi.fn())).status).toBe('tossed')
    expect(api.post).toHaveBeenLastCalledWith('/stock/7/consume', { outcome: 'expired' })
    expect((await tossLot(EXPIRING, vi.fn())).status).toBe('tossed')
    expect(api.post).toHaveBeenLastCalledWith('/stock/8/consume', { outcome: 'discarded' })
  })

  it('sends outcome and NOTHING else — no quantity key, so the endpoint consumes the whole lot', async () => {
    api.post.mockResolvedValue(consumeResponse())
    const { tossLot } = useToss()
    await tossLot({ ...EXPIRING, quantity: 5 }, vi.fn())
    const [path, body] = api.post.mock.calls[0]
    expect(path).toBe('/stock/8/consume')
    expect(Object.keys(body)).toEqual(['outcome'])
    expect(body).not.toHaveProperty('quantity')
  })

  it('skips finished / empty lots without any request', async () => {
    const { tossLot } = useToss()
    expect(await tossLot({ ...EXPIRING, finished: true }, vi.fn())).toEqual({ status: 'skipped' })
    expect(await tossLot({ ...EXPIRING, quantity: 0 }, vi.fn())).toEqual({ status: 'skipped' })
    expect(api.post).not.toHaveBeenCalled()
  })

  it('skips a lot whose consume is already in flight — no double-consume', async () => {
    let finishConsume
    api.post.mockImplementation(() => new Promise((res) => { finishConsume = res }))
    const { tossLot, tossing } = useToss()
    const first = tossLot(EXPIRING, vi.fn())
    // Views bind :disabled to this map while the request is outstanding.
    expect(tossing[8]).toBe(true)
    expect(await tossLot(EXPIRING, vi.fn())).toEqual({ status: 'skipped' })
    expect(api.post).toHaveBeenCalledTimes(1)
    finishConsume(consumeResponse())
    expect((await first).status).toBe('tossed')
    expect(tossing[8]).toBeUndefined()
  })

  it('offers Undo keyed on consumptionId from the consume response, then reloads', async () => {
    api.post.mockResolvedValueOnce(consumeResponse('ce-42'))
    const reload = vi.fn()
    const { tossLot } = useToss()
    await tossLot(EXPIRED, reload)
    // The toss itself does not refetch — the view removed the row optimistically;
    // reload exists for the undo path, which must bring the lot back.
    expect(reload).not.toHaveBeenCalled()
    expect(ui.toast.mock.calls[0][0]).toContain('Yoghurt')
    expect(undoAction().label).toBe('Undo')
    api.post.mockResolvedValueOnce({})
    await undoAction().run()
    expect(api.post).toHaveBeenLastCalledWith('/stock/7/unconsume', { consumptionId: 'ce-42' })
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('fires undo only once per toast — the one-shot flag blocks a double-fire', async () => {
    api.post.mockResolvedValue(consumeResponse('ce-1'))
    const { tossLot } = useToss()
    await tossLot(EXPIRED, vi.fn())
    const run = undoAction().run
    await run()
    await run()
    expect(api.post.mock.calls.filter(([p]) => p.endsWith('/unconsume'))).toHaveLength(1)
  })

  it('reports undo failure through ui.error instead of throwing', async () => {
    api.post.mockResolvedValueOnce(consumeResponse())
    const { tossLot } = useToss()
    await tossLot(EXPIRED, vi.fn())
    api.post.mockRejectedValueOnce(new Error('Gone'))
    await expect(undoAction().run()).resolves.toBeUndefined()
    expect(ui.error).toHaveBeenCalledWith('Gone')
  })

  it('returns "failed" (not a throw) when consume fails, so the caller can restore its row', async () => {
    api.post.mockRejectedValue(new Error('Boom'))
    const { tossLot, tossing } = useToss()
    const r = await tossLot(EXPIRING, vi.fn())
    expect(r.status).toBe('failed')
    expect(ui.error).toHaveBeenCalledWith('Boom')
    expect(ui.toast).not.toHaveBeenCalled()
    // The in-flight flag is cleared even on failure — the button re-enables.
    expect(tossing[8]).toBeUndefined()
  })
})
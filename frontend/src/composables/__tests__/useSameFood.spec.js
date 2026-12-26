/**
 * An answer decides what goes into a meal, so nobody may give one by accident: what
 * differs comes back as a sentence and is not saved, and a tap that lands while the
 * questions move does nothing.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../api', () => ({ api: { put: vi.fn(), del: vi.fn() } }))
vi.mock('../../ui', () => ({ ui: { error: vi.fn(), info: vi.fn(), success: vi.fn() } }))

import { api } from '../../api'
import { ui } from '../../ui'
import { answer, moving, pressed, saving, settle } from '../useSameFood'

const MOO = { productId: 'p1', name: 'Moo Whole Milk', state: 's1' }
const undo = () => ui.success.mock.calls.at(-1)[1].action.run()

beforeEach(() => { vi.useFakeTimers(); vi.resetAllMocks(); moving.value = saving.value = false })
afterEach(() => { vi.runAllTimers(); vi.useRealTimers() })

describe('answer', () => {
  it('sends the product, the need and the state it was asked with', async () => {
    api.put.mockResolvedValue({ before: null })
    expect(await answer(MOO, 'milk', true)).toBe('saved')
    expect(api.put).toHaveBeenCalledWith('/products/p1/counts-as',
      { need: 'milk', counts: true, state: 's1', shown: null, accepted: undefined })
    await undo()
    expect(api.del).toHaveBeenCalledWith('/products/p1/counts-as?need=milk&counts=true')
  })

  it('puts back the answer that was there', async () => {
    api.put.mockResolvedValue({ before: { counts: true, accepted: 'It differs.' } })
    await answer({ ...MOO, shown: true }, 'milk', false)
    expect(api.put.mock.calls[0][1].shown).toBe(true)
    await undo()
    expect(api.put).toHaveBeenLastCalledWith('/products/p1/counts-as',
      { need: 'milk', counts: true, state: 's1', shown: false, accepted: 'It differs.' })
    expect(api.del).not.toHaveBeenCalled()
  })

  it('hands back the sentence, and does not send a second yes by itself', async () => {
    api.put.mockRejectedValue({ data: { code: 'differs', error: 'It is vegan.' } })
    expect(await answer(MOO, 'milk', true)).toEqual({ warning: 'It is vegan.' })
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(ui.success).not.toHaveBeenCalled()
  })

  it('takes one answer at a time', async () => {
    let done
    api.put.mockReturnValue(new Promise((r) => { done = r }))
    const first = answer(MOO, 'milk', true)
    expect(pressed({ detail: 1 })).toBe(false)
    expect(pressed({ detail: 0 })).toBe(false)       // the button says "Saving…"
    await answer({ ...MOO, productId: 'p2' }, 'milk', true)
    done({ before: null })
    await first
    expect(api.put).toHaveBeenCalledTimes(1)
  })
})

describe('pressed, while the page moves', () => {
  it('does not take a tap, and says so', () => {
    settle()
    vi.advanceTimersByTime(500)
    expect(pressed({ detail: 1 })).toBe(false)
    expect(ui.info).toHaveBeenCalledWith(expect.stringContaining('Tap again'))
    vi.advanceTimersByTime(200)
    expect(pressed({ detail: 1 })).toBe(true)
  })

  it('takes a key press: that button has the focus', () => {
    settle()
    expect(pressed({ detail: 0 })).toBe(true)
    expect(ui.info).not.toHaveBeenCalled()
  })
})

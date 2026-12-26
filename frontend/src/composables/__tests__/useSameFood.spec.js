/**
 * An answer decides what goes into a meal, so nobody may give one by accident: what
 * differs comes back as a sentence and is not saved, and a tap that lands while the
 * questions move does nothing.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../api', () => ({ api: { put: vi.fn(), del: vi.fn() } }))
vi.mock('../../ui', () => ({ ui: { error: vi.fn(), success: vi.fn() } }))

import { api } from '../../api'
import { ui } from '../../ui'
import { answer, settle, waiting } from '../useSameFood'

const MOO = { productId: 'p1', name: 'Moo Whole Milk', state: 's1' }
const undo = () => ui.success.mock.calls.at(-1)[1].action.run()

beforeEach(() => { vi.useFakeTimers(); vi.resetAllMocks(); waiting.value = false })
afterEach(() => { vi.runAllTimers(); vi.useRealTimers() })

describe('answer', () => {
  it('sends the product, the need and the state it was asked with', async () => {
    api.put.mockResolvedValue({ before: null })
    expect(await answer(MOO, 'milk', true)).toBe('saved')
    expect(api.put).toHaveBeenCalledWith('/products/p1/counts-as',
      { need: 'milk', counts: true, state: 's1', accepted: undefined })
    await undo()
    expect(api.del).toHaveBeenCalledWith('/products/p1/counts-as?need=milk')
  })

  it('puts back the answer that was there', async () => {
    api.put.mockResolvedValue({ before: { counts: true, accepted: 'It differs.' } })
    await answer(MOO, 'milk', false)
    await undo()
    expect(api.put).toHaveBeenLastCalledWith('/products/p1/counts-as',
      { need: 'milk', counts: true, state: 's1', accepted: 'It differs.' })
    expect(api.del).not.toHaveBeenCalled()
  })

  it('hands back the sentence, and does not send a second yes by itself', async () => {
    api.put.mockRejectedValue({ data: { code: 'differs', error: 'It is vegan.' } })
    expect(await answer(MOO, 'milk', true)).toEqual({ warning: 'It is vegan.' })
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(ui.success).not.toHaveBeenCalled()
  })

  it('ignores a double tap, also on what takes its place', async () => {
    let done
    api.put.mockReturnValue(new Promise((r) => { done = r }))
    const first = answer(MOO, 'milk', true)
    await answer({ ...MOO, productId: 'p2' }, 'milk', true)      // while saving
    done({ before: null })
    await first
    vi.advanceTimersByTime(500)
    await answer({ ...MOO, productId: 'p2' }, 'milk', true)      // while the page moves
    expect(api.put).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(200)
    expect(waiting.value).toBe(false)
  })

  it('waits when the questions changed under the finger', async () => {
    settle()
    expect(await answer(MOO, 'milk', true)).toBe('failed')
    expect(api.put).not.toHaveBeenCalled()
  })
})

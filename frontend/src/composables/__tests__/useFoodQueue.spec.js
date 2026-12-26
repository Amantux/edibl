/**
 * "Match foods" writes to a household's products from a phone, so this pins what
 * must never happen: a save nobody tapped, a double tap answering the next
 * product, a failure that looks like success, an undo that undoes the wrong thing.
 *
 * `api` is a small fake of the server's queue, so paging is tested against a list
 * that really does shrink as products are answered.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../api', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), del: vi.fn() },
}))

import { api } from '../../api'
import { useFoodQueue } from '../useFoodQueue'

const BUTTER = { foodKey: 'usda:1', name: 'Butter, salted' }
let waiting          // ids still unanswered, in the server's order
let available

const item = (id) => ({ product: { id, name: `P${id}`, brand: '' }, status: 'none', suggestions: [BUTTER], strong: true,
  state: { foodKey: '', datasetVersion: '', dismissedAt: null } })
const refuse = (status, message, data) => Object.assign(new Error(message), { status, data })
const holds = (foodKey, dismissedAt = null) => ({ foodKey, datasetVersion: 'v', dismissedAt })
const idIn = (url) => url.split('/')[2]
const name = (q) => q.current.value?.product.name

beforeEach(() => {
  vi.useFakeTimers()
  vi.resetAllMocks()
  available = true
  waiting = Array.from({ length: 12 }, (_, i) => String(i + 1))
  api.get.mockImplementation(async (url) => {
    const p = new URLSearchParams(url.split('?')[1])
    const from = Number(p.get('offset'))
    if (!available) return { available: false, total: 0, items: [] }
    return { available: true, total: waiting.length,
      items: waiting.slice(from, from + Number(p.get('limit'))).map(item) }
  })
  const answer = async (url) => {
    const id = idIn(url)
    if (url.endsWith('/undo')) { waiting.unshift(id); return { undone: true } }
    waiting = waiting.filter((w) => w !== id)
    return { undo: { token: id } }
  }
  api.put.mockImplementation(answer)
  api.post.mockImplementation(answer)
})
afterEach(() => vi.useRealTimers())

async function open() {
  const q = useFoodQueue()
  await q.start()
  vi.runAllTimers()
  return q
}
/** Do something, then wait out the pause before the next card takes a tap. */
async function act(q, what, ...args) { await q[what](...args); vi.runAllTimers() }

describe('nothing is saved without a choice', () => {
  it('opening, skipping and undoing a skip write nothing', async () => {
    const q = await open()
    await act(q, 'skip')
    await act(q, 'undo')
    await act(q, 'skip')
    expect(api.put).not.toHaveBeenCalled()
    expect(api.post).not.toHaveBeenCalled()
    expect(waiting).toHaveLength(12)
  })

  it('a tap saves that food on that product, and says what the card showed', async () => {
    const q = await open()
    await act(q, 'choose', BUTTER)
    expect(api.put.mock.calls).toEqual([['/products/1/food-identity', { foodKey: 'usda:1', expected: item('1').state }]])
    expect(name(q)).toBe('P2')
  })

  it('the second half of a double tap does not answer the next product', async () => {
    const q = await open()
    await q.choose(BUTTER)
    expect(name(q)).toBe('P2')
    await q.choose(BUTTER)          // before the pause is over
    await q.dismiss()
    await q.skip()
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(api.post).not.toHaveBeenCalled()
    expect(name(q)).toBe('P2')
  })

  it('ignores a tap while one is being saved', async () => {
    const q = await open()
    const first = q.choose(BUTTER)
    await q.choose(BUTTER)
    await first
    expect(api.put).toHaveBeenCalledTimes(1)
  })
})

describe('getting through the list', () => {
  it('shows every product once, in order, while the list shrinks behind it', async () => {
    const q = await open()
    const seen = []
    while (q.state.value === 'card') {
      seen.push(name(q))
      expect(q.left.value).toBe(12 - seen.length + 1)
      await act(q, ['choose', 'skip', 'dismiss'][seen.length % 3], BUTTER)
    }
    expect(seen).toEqual(Array.from({ length: 12 }, (_, i) => `P${i + 1}`))
    expect(q.state.value).toBe('done')
    expect(q.skipped.size).toBe(4)
    expect(q.left.value).toBe(0)
  })

  it('offers skipped products again only when asked', async () => {
    waiting = ['1', '2']
    const q = await open()
    await act(q, 'skip')
    await act(q, 'choose', BUTTER)
    expect(q.state.value).toBe('done')
    await act(q, 'start')
    expect(name(q)).toBe('P1')
  })

  it('finds products that moved behind it while it was open', async () => {
    waiting = ['1', '2', '3', '4', '5']
    const q = await open()
    waiting = ['new', ...waiting]
    for (let i = 0; i < 5; i++) await act(q, 'skip')
    expect(name(q)).toBe('Pnew')
  })

  it('says matching is unavailable instead of finished', async () => {
    available = false
    expect((await open()).state.value).toBe('unavailable')
  })

  it('can retry when a page does not load', async () => {
    api.get.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    const q = await open()
    expect(q.state.value).toBe('error')
    await act(q, 'retry')
    expect(name(q)).toBe('P1')
  })
})

describe('undo', () => {
  it.each([['choose', BUTTER], ['dismiss']])('%s: sends back the server’s own token and returns to that product', async (how, food) => {
    const q = await open()
    await act(q, how, food)
    await act(q, 'undo')
    expect(api.post).toHaveBeenLastCalledWith('/products/1/food-identity/undo', { token: '1' })
    expect(name(q)).toBe('P1')
    expect(q.left.value).toBe(12)
    await act(q, 'skip')
    expect(name(q)).toBe('P2')      // the product it interrupted was not lost
  })

  it('works from the finished screen', async () => {
    waiting = ['1']
    const q = await open()
    await act(q, 'choose', BUTTER)
    expect(q.state.value).toBe('done')
    await act(q, 'undo')
    expect(name(q)).toBe('P1')
  })

  it('gives up when the product changed since, and says so', async () => {
    const q = await open()
    await act(q, 'choose', BUTTER)
    api.post.mockRejectedValueOnce(refuse(409, 'Changed again since.'))
    await act(q, 'undo')
    expect(q.problem.value).toBe('Changed again since.')
    expect(q.last.value).toBe(null)
    expect(name(q)).toBe('P2')
  })
})

describe('two phones, one list', () => {
  it('keeps the other person’s answer, says so, and offers no undo of it', async () => {
    const q = await open()
    api.put.mockImplementationOnce(async () => {
      waiting.shift(); throw refuse(409, 'x', { current: holds('usda:9') })
    })
    await act(q, 'choose', BUTTER)
    expect(q.last.value.kind).toBe('taken')
    expect(name(q)).toBe('P2')
    await act(q, 'undo')
    expect(api.post).not.toHaveBeenCalled()
  })

  it('never says fewer are left than it is showing', async () => {
    const q = await open()
    await act(q, 'skip')
    waiting = waiting.slice(1)       // the skipped one was answered elsewhere
    while (q.state.value === 'card') {
      expect(q.left.value).toBeGreaterThan(0)
      await act(q, 'choose', BUTTER)
    }
    expect(q.left.value).toBe(0)
  })

  it('does not call it finished because the skipped ones were answered elsewhere', async () => {
    waiting = Array.from({ length: 10 }, (_, i) => String(i + 1))
    const q = await open()
    for (let i = 0; i < 4; i++) await act(q, 'skip')
    waiting = waiting.slice(5)
    await act(q, 'skip')
    expect(name(q)).toBe('P6')
    for (let i = 0; i < 5; i++) await act(q, 'choose', BUTTER)
    expect(q.state.value).toBe('done')
    expect(q.skipped.size).toBe(0)
  })
})

describe('a save whose reply was lost', () => {
  // The first tap lands on the server, then the connection drops.
  async function lost(q, now) {
    api.put.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await act(q, 'choose', BUTTER)
    api.put.mockRejectedValueOnce(refuse(409, 'x', { current: now }))
  }

  it('tapping again succeeds, and Undo goes back to the start', async () => {
    const q = await open()
    await lost(q, holds('usda:1'))
    await act(q, 'choose', BUTTER)
    expect(q.last.value.undo).toEqual({ replacing: holds('usda:1'), restore: item('1').state })
    expect(name(q)).toBe('P2')
  })

  it('choosing something else instead replaces it, and Undo still goes back to the start', async () => {
    const q = await open()
    await lost(q, holds('usda:1'))
    api.put.mockResolvedValueOnce({ undo: { restore: holds('usda:1'), replacing: holds('usda:2') } })
    await act(q, 'choose', { foodKey: 'usda:2', name: 'Butter, without salt' })
    expect(api.put).toHaveBeenLastCalledWith('/products/1/food-identity',
      { foodKey: 'usda:2', expected: holds('usda:1') })
    expect(q.last.value.undo).toEqual({ replacing: holds('usda:2'), restore: item('1').state })
  })

  it('is still recognised after two different taps both lost their replies', async () => {
    const q = await open()
    const salted = { foodKey: 'usda:2', name: 'Butter, without salt' }
    await lost(q, holds('usda:1'))
    api.put.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await act(q, 'choose', salted)
    expect(q.problem.value).not.toBe('')
    api.put.mockRejectedValueOnce(refuse(409, 'x', { current: holds('usda:2') }))
    await act(q, 'choose', salted)
    expect(q.last.value.undo).toEqual({ replacing: holds('usda:2'), restore: item('1').state })
  })

  it('an undo whose reply was lost counts as done on the second tap', async () => {
    const q = await open()
    const restore = item('1').state
    api.put.mockResolvedValueOnce({ undo: { restore, replacing: holds('usda:1') } })
    await act(q, 'choose', BUTTER)
    api.post.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await act(q, 'undo')
    api.post.mockRejectedValueOnce(refuse(409, 'changed', { current: restore }))
    await act(q, 'undo')
    expect(q.problem.value).toBe('')
    expect(name(q)).toBe('P1')
  })

  it('is not confused with somebody else’s different answer', async () => {
    const q = await open()
    await lost(q, holds('usda:9'))
    await act(q, 'choose', BUTTER)
    expect(q.last.value.kind).toBe('taken')
  })
})

describe('when saving fails', () => {
  it.each([500, 502, 429])('status %i with no message still says something', async (status) => {
    const q = await open()
    api.put.mockRejectedValueOnce(refuse(status, ''))
    await act(q, 'choose', BUTTER)
    expect(q.problem.value).not.toBe('')
    expect(name(q)).toBe('P1')
  })

  it('a passing server error keeps Undo available', async () => {
    const q = await open()
    await act(q, 'choose', BUTTER)
    api.post.mockRejectedValueOnce(refuse(502, ''))
    await act(q, 'undo')
    expect(q.last.value.kind).toBe('choose')
    await act(q, 'undo')
    expect(name(q)).toBe('P1')
  })

  it('keeps the product on screen and says why', async () => {
    const q = await open()
    api.put.mockRejectedValueOnce(refuse(400, 'No such food.'))
    await act(q, 'choose', BUTTER)
    expect(name(q)).toBe('P1')
    expect(q.problem.value).toBe('No such food.')
    expect(q.last.value).toBe(null)
    expect(q.left.value).toBe(12)
  })

  it('does not show the browser’s own words when the server is out of reach', async () => {
    const q = await open()
    api.put.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await act(q, 'choose', BUTTER)
    expect(q.problem.value).toMatch(/Couldn’t reach Edibl/)
  })

  it('moves on when the product was deleted meanwhile', async () => {
    const q = await open()
    api.put.mockImplementationOnce(async () => { waiting.shift(); throw refuse(404, 'not found') })
    await act(q, 'choose', BUTTER)
    expect(name(q)).toBe('P2')
    expect(q.last.value.kind).toBe('gone')
    expect(q.left.value).toBe(11)
  })
})

describe('adding a food of your own', () => {
  const body = { name: ' Gochujang ', description: '', measures: [] }

  it('matches the product, moves on, and can be undone', async () => {
    const q = await open()
    await act(q, 'add', body)
    expect(api.post).toHaveBeenCalledWith('/products/1/food-identity/own', { ...body, expected: item('1').state, earlier: [] })
    expect(name(q)).toBe('P2')
    expect(q.last.value).toMatchObject({ kind: 'choose', food: { name: 'Gochujang' } })
    await act(q, 'undo')
    expect(name(q)).toBe('P1')
  })

  it('asks again for the cards it was holding, and misses none of them', async () => {
    const q = await open()
    await act(q, 'add', body)
    expect(api.get).toHaveBeenCalledTimes(2)
    const seen = []
    while (q.state.value === 'card') { seen.push(name(q)); await act(q, 'choose', BUTTER) }
    expect(seen).toEqual(Array.from({ length: 11 }, (_, i) => `P${i + 2}`))
  })

  it.each(['existing', 'similar'])('leaves a food that is already there (%s) to the form', async (key) => {
    const q = await open()
    api.post.mockRejectedValueOnce(refuse(409, 'x', { [key]: BUTTER }))
    await expect(q.add(body)).rejects.toMatchObject({ status: 409 })
    expect(name(q)).toBe('P1')
    expect(q.busy.value).toBe('')
    expect(q.problem.value).toBe('')
  })

  it('recognises its own save when only the reply was lost', async () => {
    const q = await open()
    api.post.mockRejectedValueOnce(new Error('network'))
    await expect(q.add(body)).rejects.toThrow('network')
    api.post.mockRejectedValueOnce(refuse(409, 'x', { current: holds('own:1'), yours: 'earlier' }))
    const corrected = { ...body, description: 'Hot' }
    await act(q, 'add', corrected)
    expect(api.post.mock.calls[1][1].earlier).toEqual([body])
    expect(api.put).toHaveBeenCalledWith('/own-foods/own%3A1', corrected)
    expect(q.last.value.kind).toBe('choose')
    expect(q.last.value.undo).toEqual({ replacing: holds('own:1'), added: true, restore: item('1').state })
  })

  it('takes out an item weight that was removed from the form after a lost reply', async () => {
    const q = await open()
    const clove = { item: 'clove', weight: '5', weightUnit: 'g' }
    api.post.mockRejectedValueOnce(new Error('network'))
    await expect(q.add({ ...body, items: [clove] })).rejects.toThrow('network')
    api.post.mockRejectedValueOnce(refuse(409, 'x', { current: holds('own:1'), yours: 'earlier' }))
    await act(q, 'add', { ...body, items: [] })
    expect(api.put.mock.calls[0][1].items).toEqual([{ item: 'clove', weight: null }])
  })

  it('sends nothing more when what was saved is what the form says', async () => {
    const q = await open()
    api.post.mockRejectedValueOnce(new Error('network'))
    await expect(q.add(body)).rejects.toThrow('network')
    api.post.mockRejectedValueOnce(refuse(409, 'x', { current: holds('own:1'), yours: 'this' }))
    await act(q, 'add', body)
    expect(api.put).not.toHaveBeenCalled()
    expect(q.last.value.undo.replacing).toEqual(holds('own:1'))
  })

  it('never writes over a food somebody else added under the same name', async () => {
    const q = await open()
    api.post.mockRejectedValueOnce(new Error('network'))
    await expect(q.add(body)).rejects.toThrow('network')
    api.post.mockRejectedValueOnce(refuse(409, 'x', { current: holds('own:2'), currentFood: { name: 'Gochujang' }, yours: null }))
    await act(q, 'add', body)
    expect(api.put).not.toHaveBeenCalled()
    expect(q.last.value.kind).toBe('taken')
  })

  it('does not take a food that was only chosen for the one being added', async () => {
    const q = await open()
    api.put.mockRejectedValueOnce(new Error('network'))
    await act(q, 'choose', { foodKey: 'own:9', name: 'Miso' })
    api.post.mockRejectedValueOnce(refuse(409, 'x', { current: holds('own:9'), yours: null }))
    api.post.mockResolvedValueOnce({ undo: { replacing: holds('own:1'), restore: holds('own:9'), added: true } })
    await act(q, 'add', body)
    expect(api.post.mock.calls[1][1].expected).toEqual(holds('own:9'))
    expect(q.last.value.undo.replacing).toEqual(holds('own:1'))
  })

  it('does not claim a different answer as its own', async () => {
    const q = await open()
    api.post.mockRejectedValueOnce(new Error('network'))
    await expect(q.add(body)).rejects.toThrow()
    api.post.mockRejectedValueOnce(refuse(409, 'x', { current: holds('usda:9'), currentFood: null }))
    await act(q, 'add', body)
    expect(q.last.value.kind).toBe('taken')
  })

  it('takes the food off the cards again when the add is undone', async () => {
    const q = await open()
    const state = holds('own:1')
    api.post.mockResolvedValueOnce({ undo: { replacing: state, restore: item('1').state, added: true } })
    waiting = waiting.slice(1)
    await act(q, 'add', body)
    q.current.value = { ...q.current.value, suggestions: [{ foodKey: 'own:1', name: 'Gochujang' }, BUTTER] }
    await act(q, 'undo')
    await act(q, 'skip')
    expect(q.current.value.suggestions).toEqual([BUTTER])
  })

  it('shows an edited food as it is now, and drops a deleted one', async () => {
    const q = await open()
    q.foodChanged(BUTTER.foodKey, { ...BUTTER, name: 'New' })
    expect(q.current.value.suggestions[0].name).toBe('New')
    q.foodChanged(BUTTER.foodKey, null)
    expect(q.current.value.suggestions).toEqual([])
  })
})

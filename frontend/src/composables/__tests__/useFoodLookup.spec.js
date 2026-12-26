import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../api'
import { useFoodLookup } from '../useFoodLookup'

vi.mock('../../api', () => ({ api: { post: vi.fn() } }))
const answer = { measures: [], weights: [], foods: [], sources: [],
  status: Object.fromEntries(['packet', 'photo', 'foodcore', 'web'].map((k) => [k, { status: 'ok', reason: null, message: null }])) }

describe('a paid search', () => {
  beforeEach(() => { api.post.mockReset() })
  it('is sent once, however often it is tapped while it runs', async () => {
    let reply
    api.post.mockImplementation(() => new Promise((done) => { reply = () => done(answer) }))
    const one = useFoodLookup({ productId: 'p1', name: 'Tahini' })
    const same = useFoodLookup({ productId: 'p1', name: 'Tahini' })      // another form, same food
    const running = one.web()
    await Promise.all([one.web(), same.web(), same.photo({}), one.free()])
    await Promise.resolve()
    expect(api.post).toHaveBeenCalledTimes(1)
    reply()
    await running
    expect(one.state.busy).toBe('')
    const again = one.web()                                               // asked for again: sent again
    await Promise.resolve()
    expect(api.post).toHaveBeenCalledTimes(2)
    reply()
    await again
  })
})

/** Search-as-you-type: a slow answer to an old question must never win. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

vi.mock('../../api', () => ({ api: { get: vi.fn() } }))

import { api } from '../../api'
import { useFoodSearch } from '../useFoodSearch'

const found = (name) => ({ available: true, items: [{ foodKey: name, name }] })
beforeEach(() => { vi.useFakeTimers(); vi.resetAllMocks() })
afterEach(() => vi.useRealTimers())

it('waits for a pause in typing and escapes what was typed', async () => {
  api.get.mockResolvedValue(found('Butter, salted'))
  const s = useFoodSearch()
  for (const q of ['b', 'bu', 'but', 'but&x=1']) s.query.value = q
  await vi.runAllTimersAsync()
  expect(api.get.mock.calls).toEqual([['/foods/search?q=but%26x%3D1']])
  expect(s.results.value).toHaveLength(1)
})

it('drops an answer to an older question', async () => {
  const answers = []
  api.get.mockImplementation(() => new Promise((resolve) => answers.push(resolve)))
  const s = useFoodSearch()
  s.query.value = 'milk'; await vi.runAllTimersAsync()
  s.query.value = 'butter'; await vi.runAllTimersAsync()
  answers[1](found('Butter, salted')); await vi.runAllTimersAsync()
  answers[0](found('Milk, whole')); await vi.runAllTimersAsync()
  expect(s.results.value[0].name).toBe('Butter, salted')
})

it('goes back to suggestions when the box is emptied, even mid-search', async () => {
  let answer
  api.get.mockImplementation(() => new Promise((resolve) => { answer = resolve }))
  const s = useFoodSearch()
  s.query.value = 'milk'; await vi.runAllTimersAsync()
  s.query.value = ''
  answer(found('Milk, whole')); await vi.runAllTimersAsync()
  expect(s.status.value).toBe('idle')
  expect(s.results.value).toEqual([])
})

it('tells no matches, no list and no connection apart', async () => {
  const s = useFoodSearch()
  const after = async (q) => { s.query.value = q; await vi.runAllTimersAsync(); return s.status.value }
  api.get.mockResolvedValueOnce({ available: true, items: [] })
  expect(await after('gochujang')).toBe('ready')
  api.get.mockResolvedValueOnce({ available: false, items: [] })
  expect(await after('butter')).toBe('unavailable')
  api.get.mockRejectedValueOnce(new TypeError('Failed to fetch'))
  expect(await after('milk')).toBe('error')
})

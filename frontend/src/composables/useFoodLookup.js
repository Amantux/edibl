import { reactive } from 'vue'
import { api } from '../api'
import { merge, resolved } from '../utils/lookup'
import { downscale } from '../utils/photo'

// One lookup per product (or food) for as long as the page is open:
//
//   nothing ─▶ busy: free | web | photo ─▶ result (kept, and added to)
//                 └─ stop, or no answer: says so; what was found before stays
//
// It outlives the form that started it. A search is paid for, so closing the form must
// not lose it, and the pack form shows what the food form's search found. Nothing here
// ever asks twice on its own: only a tap calls free(), web() and photo().
const LONGEST_MS = 100_000        // the server gives up at about 90 s
const kept = new Map()

// Renamed, or given another barcode: what was found was about something else.
const keyOf = (subject) => JSON.stringify([subject.productId, subject.foodKey, subject.name, subject.brand, subject.barcode])
/** What was asked about it before, or undefined. */
export const lookedUp = (subject) => kept.get(keyOf(subject))?.state

export function useFoodLookup(subject) {
  const key = keyOf(subject)
  if (!kept.has(key)) {
    kept.set(key, { state: reactive({ busy: '', since: 0, result: null, problem: '', stopped: false, asked: subject.name || '' }), stop: null })
  }
  const entry = kept.get(key)
  const { state } = entry

  async function run(kind, more) {
    if (state.busy) return
    const control = new AbortController()
    let why = ''
    entry.stop = (reason = 'stopped') => { why = reason; control.abort() }
    Object.assign(state, { busy: kind, since: Date.now(), problem: '', stopped: false })
    const timer = setTimeout(() => entry.stop('late'), LONGEST_MS)
    const paid = kind === 'free' ? '' : ' You may still be charged for it.'
    try {
      const body = { ...(subject.productId ? { productId: subject.productId } : { name: subject.name }), ...await more?.() }
      if (!control.signal.aborted) {
        state.result = merge(state.result, resolved(await api.post('/products/lookup', body, control.signal)))
      } else throw new Error('stopped before it was sent')
    } catch (e) {
      state.stopped = why === 'stopped'
      state.problem = why === 'stopped' ? `${{ photo: 'Reading', describe: 'Writing' }[kind] || 'Search'} stopped.${paid}`
        : e.unreadable || (e.status && e.status < 500 && e.message) ? e.message
          : `No answer came back.${paid} Check your connection before you try again.`
    } finally {
      clearTimeout(timer)
      state.busy = ''
    }
  }
  return {
    state,
    free: () => run('free'),
    web: () => run('web', () => {
      const name = state.asked.trim()
      return { web: true, ...(name && name !== subject.name ? { name } : {}) }
    }),
    describe: () => run('describe', () => ({ brand: subject.brand || '', describe: true })),
    photo: (file) => run('photo', async () => ({
      image: await downscale(file, 1600, 0.85).catch(() => {
        throw Object.assign(new Error('That photo can’t be read. Try a JPEG or PNG.'), { unreadable: true })
      }) })),
    stop: () => entry.stop?.(),
  }
}

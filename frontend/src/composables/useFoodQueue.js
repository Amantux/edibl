import { computed, reactive, ref, shallowRef } from 'vue'
import { api } from '../api'
import { dataChanged } from '../live'

// The "Match foods" flow, one product at a time.
//
//   loading ─▶ card ─▶ (saving) ─▶ next card … ─▶ done
//      │         ▲          └─ failed: same card, says why
//      │         └── undo ◀─ last answer or skip
//      └─▶ error (retry) · unavailable (no reference foods loaded)
//
// The server owns the queue: an answered product leaves it, so refreshing or
// coming back tomorrow resumes on its own. Only skips live here, and they are
// meant to be forgotten.
//
// Nothing is saved except from choose(), dismiss() and add(), which only a tap calls.
const PAGE = 5
// The next card puts its choices where the last ones were, so the second half of
// a double tap would answer a product nobody has read yet.
const ARM_MS = 400

/** Did the server answer? Without one (or with a 5xx) a save may still have landed. */
const refused = (e) => !!e?.status && e.status < 500

/** After a lost reply: the product already has the food one of our attempts described
 *  (`yours`, the server compares). Send the form again only if it was corrected since. */
export async function resume({ current, yours }, body, earlier = []) {
  if (yours === 'earlier') {
    // An item weight that was taken out of the form since has to be named to go.
    const gone = earlier.flatMap((b) => b.items || []).filter((i) => !body.items?.some((n) => n.item === i.item))
    await api.put(`/own-foods/${encodeURIComponent(current.foodKey)}`, gone.length
      ? { ...body, items: [...gone.map((i) => ({ item: i.item, weight: null })), ...(body.items || [])] } : body)
  }
  return { replacing: current, added: true }
}
const same = (a, b) => !!a && !!b
  && ['foodKey', 'datasetVersion', 'dismissedAt'].every((k) => (a[k] ?? null) === (b[k] ?? null))

export function explain(e) {
  return refused(e) && e.message ? e.message
    : 'Couldn’t reach Edibl, so this may not be saved. Check your connection and tap it again.'
}

export function useFoodQueue({ armMs = ARM_MS } = {}) {
  const state = ref('loading')       // loading | card | done | error | unavailable
  const current = ref(null)          // the queue item on screen
  const busy = ref('')               // '' | 'choose' | 'dismiss' | 'undo'
  const armed = ref(false)
  const problem = ref('')
  const last = ref(null)             // { kind, item, food?, undo? } — what Undo reverts
  const answered = ref(0)
  const skipped = reactive(new Set())
  const total = ref(0)               // still waiting on the server, skipped included
  const buffer = shallowRef([])      // fetched, not shown yet
  // Never fewer than we are holding: `skipped` can include products somebody else
  // has answered since, and "0 left" above a card is nonsense.
  const left = computed(() => Math.max(total.value - skipped.size,
    buffer.value.length + (current.value ? 1 : 0)))

  // How many waiting products we have already been given. Answering one removes it
  // from the server's list, so this moves back by one and the next page still
  // starts at the first product we have not seen.
  let cursor = 0
  let timer = null
  // Set when saves got no reply: { item, wants: [(state) => mine?], bodies }, to
  // recognise them later.
  let unsure = null

  async function fill() {
    // A second pass from the top catches products another device's answers moved
    // behind the cursor. It also sees which skipped ones are really still waiting.
    for (const last of cursor ? [false, true] : [true]) {
      if (last) cursor = 0
      const waiting = new Set()
      for (;;) {
        const r = await api.get(`/products/food-queue?limit=${PAGE}&offset=${cursor}`)
        if (!r.available) return false
        total.value = r.total
        cursor += r.items.length
        for (const i of r.items) waiting.add(i.product.id)
        buffer.value = r.items.filter((i) => !skipped.has(i.product.id))
        if (buffer.value.length) return true
        if (!r.items.length || cursor >= r.total) break
      }
      if (last) for (const id of [...skipped]) if (!waiting.has(id)) skipped.delete(id)
    }
    return true
  }

  function show(item) {
    current.value = item
    state.value = 'card'
    armed.value = false
    clearTimeout(timer)
    timer = setTimeout(() => { armed.value = true }, armMs)
  }

  async function next() {
    current.value = null
    if (!buffer.value.length) {
      state.value = 'loading'
      try {
        if (!await fill()) { state.value = 'unavailable'; return }
      } catch (e) {
        state.value = 'error'
        return
      }
    }
    if (buffer.value.length) {
      const [first, ...rest] = buffer.value
      buffer.value = rest
      show(first)
    } else state.value = 'done'
  }

  function leftTheQueue() { total.value--; cursor-- }

  /** Save one answer, telling the server what this card shows. */
  async function save(item, send, wants, kind, body) {
    const url = `/products/${item.product.id}/food-identity`
    const attempt = async (expected) => {
      try {
        return await send(url, expected, unsure?.item === item ? unsure.bodies : [])
      } catch (e) {
        if (!refused(e)) {
          const before = unsure?.item === item ? unsure : { wants: [], bodies: [] }
          unsure = { item, wants: [...before.wants, wants], bodies: [body, ...before.bodies].filter(Boolean) }
        }
        throw e
      }
    }
    try {
      return await attempt(item.state)
    } catch (e) {
      const now = e?.status === 409 && e.data?.current
      // Our own earlier tap did land; only its reply was lost. Carry on from there,
      // but let Undo go back to what the person started from.
      if (now && unsure?.item === item && unsure.wants.some((w) => w(now, e.data))) {
        const undo = kind === 'add' && e.data.yours ? await resume(e.data, body, unsure?.bodies)
          : wants(now, e.data) ? { replacing: now } : (await attempt(now)).undo
        return { undo: { ...undo, restore: item.state } }
      }
      throw e
    }
  }

  async function answer(kind, send, wants, food, body) {
    const item = current.value
    if (!item || busy.value || !armed.value) return
    busy.value = kind
    problem.value = ''
    try {
      const r = await save(item, send, wants, kind, body)
      last.value = { kind: kind === 'add' ? 'choose' : kind, item, food, undo: r.undo }
      if (kind === 'add') refetch()               // the next cards may suggest it
      answered.value++
    } catch (e) {
      // Deleted, or answered on another device: either way it is not ours to answer.
      // A 409 can also be about the food being added; that is for the form.
      const about = e?.data?.existing || e?.data?.similar
      const gone = e?.status === 404 ? 'gone' : e?.status === 409 && !about && 'taken'
      if (!gone && kind === 'add') throw e        // the form is open and says why
      if (!gone) { problem.value = explain(e); return }
      last.value = { kind: gone, item }
    } finally {
      busy.value = ''
    }
    leftTheQueue()
    dataChanged()
    await next()
  }
  const choose = (food) =>
    answer('choose', (url, expected) => api.put(url, { foodKey: food.foodKey, expected }),
      (now) => now.foodKey === food.foodKey, food)
  const dismiss = () =>
    answer('dismiss', (url, expected) => api.post(`${url}/dismiss`, { expected }),
      (now) => !!now.dismissedAt)

  /** Add a food of the household's own and match this product to it. Rejects when the
   *  form has to answer: a bad value, or a food of that name that is there already. */
  const add = (body) =>
    answer('add', (url, expected, earlier) => api.post(`${url}/own`, { ...body, expected, earlier }),
      (now, data) => !!data?.yours,
      { name: body.name.trim() }, body)

  /** Forget the cards fetched but not shown, so they come back up to date. */
  function refetch() {
    cursor = Math.max(cursor - buffer.value.length, 0)
    buffer.value = []
  }

  /** One of the household's foods was edited, or deleted (`food` is null). */
  function foodChanged(key, food) {
    refetch()
    const c = current.value
    if (!c) return
    const suggestions = c.suggestions.map((f) => (f.foodKey === key ? food : f)).filter(Boolean)
    current.value = { ...c, suggestions, strong: c.strong && c.suggestions[0]?.foodKey !== key }
  }

  async function skip() {
    const item = current.value
    if (!item || busy.value || !armed.value) return
    problem.value = ''
    skipped.add(item.product.id)
    last.value = { kind: 'skip', item }
    await next()
  }

  async function undo() {
    const was = last.value
    if (!was?.undo && was?.kind !== 'skip') return
    if (busy.value || state.value === 'loading') return
    problem.value = ''
    if (was.kind === 'skip') {
      skipped.delete(was.item.product.id)
    } else {
      busy.value = 'undo'
      try {
        await api.post(`/products/${was.item.product.id}/food-identity/undo`, was.undo)
      } catch (e) {
        // Already back as it was: an earlier Undo landed and only its reply was lost.
        if (!(e?.status === 409 && same(e.data?.current, was.undo.restore))) {
          problem.value = explain(e)
          if ([400, 404, 409].includes(e?.status)) last.value = null   // asking again cannot help
          return
        }
      } finally {
        busy.value = ''
      }
      total.value++
      cursor++
      answered.value--
      // The food this answer added is gone again, so no card may still suggest it.
      if (was.undo.added) foodChanged(was.undo.replacing.foodKey, null)
      dataChanged()
    }
    last.value = null
    if (current.value) buffer.value = [current.value, ...buffer.value]
    show(was.item)
  }

  function start() {
    if (busy.value) return
    skipped.clear()
    buffer.value = []
    cursor = 0
    last.value = null
    return next()
  }

  return { state, current, busy, armed, problem, last, answered, skipped, left,
    choose, dismiss, add, foodChanged, skip, undo, start, retry: next }
}

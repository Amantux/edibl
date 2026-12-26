// A person's answer to "Does Moo Whole Milk count as milk?", from the meal plan, after
// cooking, or on the product. The server keeps it for that one product (services/food_answers).
import { ref } from 'vue'
import { api } from '../api'
import { ui } from '../ui'
import { dataChanged } from '../live'

// An answered question goes away, and the next one moves up to where the finger is. So
// no TAP is taken for a moment after that. A key press goes to the button that has the
// focus, wherever that moved to, so it is always meant.
const SETTLE_MS = 600
export const moving = ref(false)
export const saving = ref(false)
let timer
export function settle() {
  moving.value = true
  clearTimeout(timer)
  timer = setTimeout(() => { moving.value = false }, SETTLE_MS)
}

/** Whether a press of a button counts. One that does not is never ignored in silence:
 *  while saving the button says so, and else this does, also to a screen reader. */
export function pressed(event) {
  if (saving.value) return false
  if (moving.value && event.detail > 0) {      // 0: pressed with a key
    ui.info('The page just moved, so that tap did not count. Tap again.')
    return false
  }
  return true
}

const url = (id) => `/products/${id}/counts-as`

/** Save an answer. `shown` is the answer that was on the page, if any. Returns 'saved', the sentence a yes needs a second yes for
 *  ({ warning }), or 'failed' (said in a toast). */
export async function answer({ productId, name, state, shown = null }, need, counts, accepted) {
  if (saving.value) return 'failed'
  saving.value = true
  try {
    const { before } = await api.put(url(productId), { need, counts, state, shown, accepted })
    ui.success(`${name} ${counts ? 'counts' : 'doesn’t count'} as ${need} from now on.`, {
      timeout: 8000,
      action: { label: 'Undo', run: () => undo(productId, need, counts, state, before) } })
    dataChanged()
    return 'saved'
  } catch (e) {
    if (e?.data?.code === 'differs') return { warning: e.data.error }
    ui.error(e.message || 'Your answer could not be saved.')
    dataChanged()                    // it may have changed: ask from what is there now
    return 'failed'
  } finally { saving.value = false; settle() }
}

async function undo(productId, need, counts, state, before) {
  try {
    if (before) await api.put(url(productId), { need, state, shown: counts, ...before })
    else await api.del(`${url(productId)}?need=${encodeURIComponent(need)}&counts=${counts}`)
  } catch (e) { ui.error(e.message || 'That could not be undone.') }
  settle()
  dataChanged()
}

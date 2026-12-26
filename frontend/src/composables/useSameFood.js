// A person's answer to "Does Moo Whole Milk count as milk?", from the meal plan, after
// cooking, or on the product. The server keeps it for that one product (services/food_answers).
import { ref } from 'vue'
import { api } from '../api'
import { ui } from '../ui'
import { dataChanged } from '../live'

// An answered question goes away, and the next one moves up to where the finger is. So
// no answer is taken while the page moves, nor while one is being saved.
const SETTLE_MS = 600
export const waiting = ref(false)
let timer
export function settle() {
  waiting.value = true
  clearTimeout(timer)
  timer = setTimeout(() => { waiting.value = false }, SETTLE_MS)
}

const url = (id) => `/products/${id}/counts-as`

/** Save an answer. Returns 'saved', the sentence a yes needs a second yes for
 *  ({ warning }), or 'failed' (said in a toast). */
export async function answer({ productId, name, state }, need, counts, accepted) {
  if (waiting.value) return 'failed'
  clearTimeout(timer)
  waiting.value = true
  try {
    const { before } = await api.put(url(productId), { need, counts, state, accepted })
    ui.success(`${name} ${counts ? 'counts' : 'doesn’t count'} as ${need} from now on.`, {
      timeout: 8000,
      action: { label: 'Undo', run: () => undo(productId, need, state, before) } })
    dataChanged()
    return 'saved'
  } catch (e) {
    if (e?.data?.code === 'differs') return { warning: e.data.error }
    ui.error(e.message || 'Your answer could not be saved.')
    dataChanged()                    // it may have changed: ask from what is there now
    return 'failed'
  } finally { settle() }
}

async function undo(productId, need, state, before) {
  try {
    if (before) await api.put(url(productId), { need, state, ...before })
    else await api.del(`${url(productId)}?need=${encodeURIComponent(need)}`)
  } catch (e) { ui.error(e.message || 'That could not be undone.') }
  settle()
  dataChanged()
}

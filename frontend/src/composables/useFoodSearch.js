import { ref, watch } from 'vue'
import { api } from '../api'

/** Search the reference foods as someone types. Only ever reads. */
export function useFoodSearch({ wait = 250 } = {}) {
  const query = ref('')
  const results = ref([])
  const status = ref('idle')      // idle | loading | ready | error | unavailable
  const more = ref(false)           // the list was cut short
  let timer = null
  let latest = 0

  async function run() {
    const mine = ++latest
    status.value = 'loading'
    try {
      const r = await api.get(`/foods/search?q=${encodeURIComponent(query.value.trim())}`)
      if (mine !== latest) return      // a slow answer to an older question
      results.value = r.items || []
      more.value = !!r.more
      status.value = r.available ? 'ready' : 'unavailable'
    } catch (e) {
      if (mine !== latest) return
      results.value = []
      status.value = 'error'
    }
  }
  watch(query, (q) => {
    clearTimeout(timer)
    latest++                           // whatever is in flight is out of date now
    if (q.trim().length < 2) { results.value = []; status.value = 'idle'; return }
    status.value = 'loading'
    timer = setTimeout(run, wait)
  }, { flush: 'sync' })

  return { query, results, status, more, retry: run }
}

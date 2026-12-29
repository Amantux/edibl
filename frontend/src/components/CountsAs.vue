<script setup>
// What this product was said to count as, or not, on its own page. One tap changes it.
import { nextTick, ref, watch } from 'vue'
import { api } from '../api'
import { dataVersion } from '../live'
import { answer, moving, pressed, saving } from '../composables/useSameFood'

const props = defineProps({ product: { type: Object, required: true } })
const known = ref(null)
const warned = ref(null)                       // { need, warning }

async function load() {
  const id = props.product.id
  try {
    const got = await api.get(`/products/${id}/counts-as`)
    if (id === props.product.id) known.value = got
  } catch (e) { if (id === props.product.id) known.value = null }   // the plan still asks
}
watch(() => [props.product.id, dataVersion.value], ([id], was) => {
  if (id !== was?.[0]) { known.value = null; warned.value = null }
  load()
}, { immediate: true })

const HOW = { mcp: 'Answered through MCP.', key: 'Answered through another app.' }

function show(line, warning) {
  warned.value = warning
  nextTick(() => line.focus())                 // the pressed button may be gone
}
async function change(event, need, counts, accepted) {
  if (!pressed(event)) return
  const line = event.currentTarget.closest('.line')
  const got = await answer({ productId: props.product.id, name: props.product.name,
    state: known.value.state, shown: !counts }, need, counts, accepted)
  show(line, got.warning ? { need, warning: got.warning } : null)
}
function refuse(event) {
  if (pressed(event)) show(event.currentTarget.closest('.line'), null)
}
</script>

<template>
  <div v-for="a in known?.answers || []" :key="a.need" class="line" tabindex="-1" role="group"
       :aria-label="warned?.need === a.need ? warned.warning : `${a.counts ? 'Counts as' : 'Not'} ${a.need}`">
    <template v-if="warned?.need === a.need">
      <span class="text">{{ warned.warning }}</span>
      <span class="acts">
        <button type="button" class="linkbtn" :aria-disabled="moving || saving" @click="refuse">No</button>
        <button type="button" class="linkbtn" :aria-disabled="moving || saving" @click="change($event, a.need, true, warned.warning)">{{ saving ? 'Saving…' : 'Yes, count it' }}</button></span>
    </template>
    <template v-else>
      <span class="text">{{ a.counts ? 'Counts as' : 'Not' }} {{ a.need }}
        <span v-if="HOW[a.via]" class="how">{{ HOW[a.via] }}</span></span>
      <button type="button" class="linkbtn" :aria-disabled="moving || saving"
              :aria-label="a.counts ? `Change to: not ${a.need}` : `Change to: counts as ${a.need}`"
              @click="change($event, a.need, !a.counts)">{{ saving ? 'Saving…' : 'Change' }}</button>
    </template>
  </div>
</template>

<style scoped>
.line { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 16px; font-size: .9rem; }
.line:focus { outline: none; }
.line:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; }
.text { flex: 1 1 180px; min-width: 0; overflow-wrap: anywhere; }
.how { display: block; color: var(--muted); }
.acts { display: flex; gap: 24px; }
.linkbtn { min-height: 44px; min-width: 44px; }
[aria-disabled="true"] { opacity: .5; }
</style>

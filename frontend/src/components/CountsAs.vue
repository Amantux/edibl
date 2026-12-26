<script setup>
// What this product was said to count as, or not, on its own page. One tap changes it.
import { ref, watch } from 'vue'
import { api } from '../api'
import { dataVersion } from '../live'
import { answer, waiting } from '../composables/useSameFood'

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

async function change(need, counts, accepted) {
  const got = await answer({ productId: props.product.id, name: props.product.name, state: known.value.state },
    need, counts, accepted)
  warned.value = got.warning ? { need, warning: got.warning } : null
}
</script>

<template>
  <div v-for="a in known?.answers || []" :key="a.need" class="line">
    <template v-if="warned?.need === a.need">
      <span class="text" role="alert">{{ warned.warning }}</span>
      <span class="acts">
        <button type="button" class="linkbtn" :disabled="waiting" @click="warned = null">No</button>
        <button type="button" class="linkbtn" :disabled="waiting" @click="change(a.need, true, warned.warning)">Yes, count it</button></span>
    </template>
    <template v-else>
      <span class="text">{{ a.counts ? 'Counts as' : 'Not' }} {{ a.need }}</span>
      <button type="button" class="linkbtn" :disabled="waiting"
              :aria-label="a.counts ? `Change to: not ${a.need}` : `Change to: counts as ${a.need}`"
              @click="change(a.need, !a.counts)">Change</button>
    </template>
  </div>
</template>

<style scoped>
.line { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 16px; font-size: .9rem; }
.text { flex: 1 1 180px; min-width: 0; overflow-wrap: anywhere; }
.acts { display: flex; gap: 24px; }
.linkbtn { min-height: 44px; min-width: 44px; }
</style>

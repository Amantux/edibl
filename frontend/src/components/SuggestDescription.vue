<script setup>
// "Suggest a description": the household's AI provider writes one, only when asked. The
// words are a model's own, so they are shown with that and never with a source. Nothing
// is filled in until "Use", and nothing is saved here.
import { computed, nextTick, onMounted, ref } from 'vue'
import { api } from '../api'
import { lookedUp, useFoodLookup } from '../composables/useFoodLookup'

const props = defineProps({
  name: { type: String, default: '' },
  brand: { type: String, default: '' },
  now: { type: String, default: '' },                // the description in the form
})
const emit = defineEmits(['use'])

const enabled = ref(false)
onMounted(() => { api.get('/assistant/config').then((c) => { enabled.value = c.enabled }).catch(() => {}) })

const subject = computed(() => ({ name: props.name.trim(), brand: props.brand.trim() }))
const asked = ref(0)               // the answers are kept outside, so say when there is one more
const state = computed(() => (asked.value, lookedUp(subject.value)))
const busy = computed(() => state.value?.busy === 'describe')
const written = computed(() => state.value?.result?.written || '')
const nameless = ref(false)
const line = computed(() => {
  if (!subject.value.name) return nameless.value ? 'Give the food a name first.' : ''
  if (busy.value) return 'Writing a description. This can take up to 90 seconds.'
  return state.value?.problem || state.value?.result?.status.description?.message || ''
})
function ask() {
  nameless.value = !subject.value.name
  if (nameless.value || state.value?.busy) return
  const lookup = useFoodLookup(subject.value)
  asked.value += 1
  lookup.describe()
}
// Its words in the form stay marked as such, also under another name, until edited.
const used = ref('')
const before = ref('')
const inForm = computed(() => !!used.value && props.now === used.value)
const note = ref(null)
async function take() {
  before.value = props.now.trim() ? props.now : ''
  used.value = written.value
  emit('use', written.value)
  await nextTick()
  note.value?.focus()              // the button is gone
}
</script>

<template>
  <div v-if="enabled" class="sd">
    <p class="sd-help">Uses your household’s AI provider and costs a little each time. It sends {{ subject.brand ? 'the name and brand' : 'the name' }}, nothing else.</p>
    <div class="sd-acts">
      <button type="button" class="secondary" :aria-disabled="busy" @click="ask">{{ written ? 'Suggest another description' : 'Suggest a description' }}</button>
      <button v-if="busy" type="button" class="secondary" @click="useFoodLookup(subject).stop()">Stop</button>
    </div>
    <p class="sd-line" role="status">{{ line }}</p>
    <div v-if="inForm || written" ref="note" tabindex="-1" class="sd-card">
      <p v-if="inForm"><strong>The description above was written by your AI provider, not checked.</strong> It is not saved yet.</p>
      <p v-else><strong>Written by your AI provider, not checked:</strong></p>
      <p v-if="!inForm || written !== used" class="sd-text">{{ written }}</p>
      <p>It may be wrong. Don’t use it to check for allergens; read the packet.</p>
      <div class="sd-acts">
        <button v-if="written && now !== written" type="button" class="secondary" @click="take">{{ now.trim() ? 'Replace the description' : 'Use as description' }}</button>
        <button v-if="inForm && before" type="button" class="secondary" @click="emit('use', before)">Put mine back</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.sd { margin: 0 0 16px; }
.sd-acts { display: flex; flex-wrap: wrap; gap: 8px; }
.sd button { min-height: 44px; white-space: normal; }
.sd-help { margin: 0 0 8px; font-size: .85rem; color: var(--muted); }
.sd-line { margin: 0; font-size: .9rem; }
.sd-line:not(:empty) { margin-top: 8px; }
.sd-card { margin-top: 12px; padding: 12px; background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--radius-sm); outline: none; }
.sd-card p { margin: 0 0 8px; font-size: .85rem; }
.sd-card .sd-text { font-size: 1rem; overflow-wrap: anywhere; }
</style>

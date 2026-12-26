<script setup>
// "Look it up", inside a form that weights are typed into. It shows what the packet,
// the list of foods, a label photo and the web say, and hands ONE number at a time to
// the form (`use`). Nothing is chosen for the person and nothing is saved here.
import { computed, nextTick, onMounted, onUnmounted, ref, useId } from 'vue'
import { api } from '../api'
import { useFoodLookup } from '../composables/useFoodLookup'
import { groups, notes } from '../utils/lookup'
import FoundFrom from './FoundFrom.vue'

const props = defineProps({
  subject: { type: Object, required: true },         // { productId?, foodKey?, name, brand, barcode }
  choices: { type: Object, required: true },         // GET /own-foods/measures
  takes: { type: Array, required: true },            // 'measure' | 'item' | 'pack': what this form holds
  elsewhere: { type: Object, default: () => ({}) },  // kind -> where a weight of that kind goes
  now: { type: Function, required: true },           // (row) => { used, says }: what the form has
  adding: { type: Boolean, default: false },
})
const emit = defineEmits(['use', 'go'])            // `go`: to where a taken number is

const { state, free, web, photo, stop } = useFoodLookup(props.subject)
const id = useId()
const open = ref(false)
const panel = ref(null)
const ai = ref(null)               // null until known; then whether there is a provider
async function show() {
  open.value = true
  api.get('/assistant/config').then((c) => { ai.value = c }).catch(() => {})
  if (!state.result && !state.busy) free()
  await nextTick()
  panel.value?.focus()
}
async function take(row) {
  emit('use', row)
  await nextTick()
  document.getElementById(`${id}-go-${row.id}`)?.focus()      // its button is gone
}
const opener = ref(null)
async function hide() { open.value = false; await nextTick(); opener.value?.focus() }

const clock = ref(Date.now())
let tick
onMounted(() => { tick = setInterval(() => { clock.value = Date.now() }, 1000) })
onUnmounted(() => clearInterval(tick))
const seconds = computed(() => Math.max(0, Math.round((clock.value - state.since) / 1000)))
const doing = computed(() => ({
  free: 'Checking the packet and the list of foods…',
  web: 'Searching the web and reading the pages. This can take up to 90 seconds.',
  photo: 'Reading the photo. This can take up to 90 seconds.' })[state.busy] || '')

const all = computed(() => (state.result ? groups(state.result, props.choices) : []))
const here = computed(() => all.value.filter((g) => props.takes.includes(g.kind)))
const others = computed(() => [...new Set(all.value.map((g) => g.kind))]
  .filter((k) => !props.takes.includes(k) && props.elsewhere[k]).map((k) => props.elsewhere[k]))
const why = computed(() => (state.result ? notes(state.result.status) : []))
const listed = computed(() => (props.adding ? (state.result?.foods || []).map((f) => f.name) : []))
const searched = computed(() => state.result && state.result.status.web.reason !== 'not_asked')
function pickPhoto(e) {
  const file = e.target.files?.[0]
  e.target.value = ''
  if (file) photo(file)
}
</script>

<template>
  <div class="fl">
    <template v-if="!open">
      <button ref="opener" type="button" class="secondary fl-open" @click="show">{{ state.result || state.busy ? 'Show what was found' : 'Look it up' }}</button>
      <p v-if="!state.result && !state.busy" class="fl-help">Checks the packet and the list of foods. This is free.</p>
    </template>
    <section v-else ref="panel" class="fl-panel" tabindex="-1" :aria-labelledby="`${id}-t`">
      <div class="fl-head"><h4 :id="`${id}-t`">Look it up</h4>
        <button type="button" class="linkbtn" @click="hide">Hide</button></div>

      <div v-if="state.busy" class="fl-busy">
        <p role="status">{{ doing }}</p><span class="fl-secs" aria-hidden="true">{{ seconds }} s</span>
        <button type="button" class="secondary" @click="stop">Stop</button>
      </div>
      <p v-if="state.problem" class="fl-problem" :class="{ calm: state.stopped }" role="alert">{{ state.problem }}
        <button v-if="!state.result && !state.busy" type="button" class="linkbtn" @click="free">Try again</button></p>

      <template v-if="state.result">
        <p v-if="here.length" class="fl-help">Estimates, and some can be wrong. Compare each with its quote and your packet. “Use” only fills in the form.</p>
        <p v-else-if="!state.busy" class="fl-none">No weight found for this form{{ searched ? '' : ' yet' }}.</p>
        <div v-for="g in here" :key="g.key" class="fl-group">
          <h5 :id="`${id}-${g.key}`" :class="{ 'fl-hidden': g.rows.length === 1 }">{{ g.title }}</h5>
          <p v-if="g.differ" class="fl-caution">These don’t agree. Your packet or your scales can settle it.</p>
          <ul class="fl-rows" :aria-labelledby="`${id}-${g.key}`">
            <li v-for="r in g.rows" :key="r.id" class="fl-row">
              <strong class="fl-says">{{ r.says }}</strong>
              <span v-if="r.also" class="fl-also">{{ r.also }}</span>
              <FoundFrom :found="r.found" />
              <span v-if="r.sources.length > 1" class="fl-also">Also in {{ r.sources.slice(1).map((s) => s.title).join(', ') }}</span>
              <p v-if="now(r).used" class="fl-taken"><strong>In the form, not saved yet.</strong>
                <button :id="`${id}-go-${r.id}`" type="button" class="linkbtn" :aria-label="`Go to it: ${r.says}`" @click="emit('go', r)">Go to it</button></p>
              <button v-else type="button" class="secondary fl-use" :aria-label="`Use ${r.says}, from ${r.found.title}`"
                      @click="take(r)">{{ now(r).says ? `Use instead of ${now(r).says}` : 'Use' }}</button>
            </li>
          </ul>
        </div>
        <p v-if="others.length" class="fl-help">Also found: {{ others.join(' ') }} This form can’t save {{ others.length > 1 ? 'those' : 'it' }}.</p>
        <p v-if="listed.length" class="fl-help">The list of foods may have it already: {{ listed.join('; ') }}. If one is right, cancel and choose that.</p>
        <ul v-if="why.length" class="fl-why">
          <li v-for="n in why" :key="n.kind"><strong>{{ n.name }}:</strong> {{ n.text }}</li>
        </ul>
      </template>

      <div v-if="!state.busy && (state.result || state.problem)" class="fl-more">
        <p v-if="ai && !ai.enabled" class="fl-help">To search the web or read a label photo, Edibl needs an AI provider. Add one in Settings, AI.</p>
        <template v-else>
          <p class="fl-help">These two use your household’s AI provider and cost a little each time.</p>
          <label class="field"><span>Search the web for</span>
            <input v-model="state.asked" type="text" maxlength="120" autocomplete="off" :aria-describedby="`${id}-cost`"
                   @keydown.enter.prevent /></label>
          <button type="button" class="secondary" :disabled="!state.asked.trim()" @click="web">{{ searched ? 'Search the web again' : 'Search the web' }}</button>
          <label class="btn fl-photo"><input type="file" class="fl-file" accept="image/*" capture="environment" @change="pickPhoto" />Read a label photo</label>
          <p :id="`${id}-cost`" class="fl-help">The search sends the name, brand and barcode. Reading a photo sends only the photo.</p>
        </template>
      </div>
    </section>
  </div>
</template>

<style scoped>
.fl { margin: 0 0 16px; }
.fl-open, .fl-more button, .fl-photo { min-height: 44px; }
.fl-panel { padding: 12px; background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--radius-sm); outline: none; }
.fl-head { display: flex; align-items: center; justify-content: space-between; }
.fl-head h4 { margin: 0; font-size: 1rem; }
.fl .linkbtn { min-height: 44px; min-width: 44px; }
.fl-help, .fl-none { margin: 8px 0; font-size: .85rem; }
.fl > .fl-help { color: var(--muted); }
.fl-hidden { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
.fl-busy { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin: 8px 0; }
.fl-busy p { flex: 1 1 180px; margin: 0; font-size: .9rem; }
.fl-secs { min-width: 40px; text-align: right; color: var(--muted); font-size: .9rem; font-variant-numeric: tabular-nums; }
.fl-busy button { min-height: 44px; }
.fl-problem { margin: 8px 0; color: var(--danger-text); font-size: .9rem; }
.fl-problem.calm { color: var(--text); }
.fl-group { margin: 16px 0 0; }
.fl-group h5 { margin: 0 0 8px; font-size: .8rem; font-weight: 600; }
.fl-rows { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 8px; margin: 0; padding: 0; list-style: none; }
.fl-row { display: flex; flex-direction: column; gap: 4px; padding: 12px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-sm); overflow-wrap: anywhere; }
.fl-says { font-variant-numeric: tabular-nums; }
.fl-also { font-size: .85rem; color: var(--muted); }
.fl-caution { margin: 0 0 8px; font-size: .85rem; font-weight: 600; color: var(--warning-text); }
.fl-use, .fl-taken { min-height: 44px; margin: auto 0 0; white-space: normal; }
.fl-taken { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 0 12px; font-size: .9rem; }
.fl-why { margin: 12px 0 0; padding: 0; list-style: none; font-size: .85rem; }
.fl-why li { margin-bottom: 4px; }
.fl-more { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; padding-top: 16px; border-top: 1px solid var(--border); }
.fl-more .field { flex: 1 1 100%; margin: 0; }
.fl-more .fl-help { flex: 1 1 100%; margin: 0; }
.fl-more button, .fl-photo { flex: 1 1 150px; }
.fl-photo { display: inline-flex; align-items: center; justify-content: center; background: var(--surface); color: var(--text); border: 1px solid var(--border); }
.fl-photo:focus-within { outline: 2px solid var(--accent); outline-offset: 2px; }
.fl-file { position: absolute; width: 1px; height: 1px; opacity: 0; }
/* 16px: anything smaller makes iOS zoom the page when the field is tapped. */
.fl-more .field input { font-size: 16px; padding: 12px; border-color: var(--muted); }
.fl-more .field span { color: var(--text); }
</style>

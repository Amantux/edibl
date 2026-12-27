<script setup>
// "Look it up", inside a form that weights are typed into. It shows what the packet,
// the list of foods, a label photo and the web say, and hands ONE number at a time to
// the form (`use`). Nothing is chosen for the person and nothing is saved here.
import { computed, nextTick, onMounted, onUnmounted, ref, useId, watch } from 'vue'
import { api } from '../api'
import { useFoodLookup } from '../composables/useFoodLookup'
import { ending, groups, notes, repeats } from '../utils/lookup'
import FoundFrom from './FoundFrom.vue'

const props = defineProps({
  subject: { type: Object, required: true },         // { productId?, foodKey?, name, brand, barcode }
  choices: { type: Object, required: true },         // GET /own-foods/measures
  takes: { type: Array, required: true },            // 'description' | 'measure' | 'item' | 'pack': what this form holds
  elsewhere: { type: Object, default: () => ({}) },  // kind -> where a weight of that kind goes
  now: { type: Function, required: true },           // (row) => { used, says, mine? }: what the form has
  called: { type: String, default: '' },             // the food's name in the form
  adding: { type: Boolean, default: false },
})
const emit = defineEmits(['use', 'go', 'back'])    // `go`: to where a taken number is; `back`: their own text again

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
// Starting, stopping and ending each take away the button that was just used, and the
// focus with it. Somebody who is typing elsewhere keeps theirs.
watch(() => state.busy, () => { if (document.activeElement === document.body) panel.value?.focus() }, { flush: 'post' })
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
const here = computed(() => all.value.filter((g) => props.takes.includes(g.kind)
  && !(g.kind === 'description' && repeats(g.rows[0].says, props.called))))
const others = computed(() => [...new Set(all.value.map((g) => g.kind))]
  .filter((k) => !props.takes.includes(k) && props.elsewhere[k]).map((k) => props.elsewhere[k]))
const weights = computed(() => here.value.filter((g) => g.kind !== 'description').reduce((n, g) => n + g.rows.length, 0))
const described = computed(() => here.value.some((g) => g.kind === 'description'))
const why = computed(() => (state.result ? notes(state.result.status) : []))
const listed = computed(() => (props.adding ? (state.result?.foods || []).map((f) => f.name) : []))
const searched = computed(() => state.result && state.result.status.web.reason !== 'not_asked')
const line = computed(() => doing.value || ending(state, weights.value, searched.value, described.value))
// The server only looks up a real product code.
const sendsBarcode = computed(() => props.choices.barcodeLookup && /^\d{6,14}$/.test((props.subject.barcode || '').trim()))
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
      <p v-if="!state.result && !state.busy" class="fl-help">Checks the packet and the list of foods for weights{{ takes.includes('description') ? ' and the kind of food' : '' }}. This is free.{{ sendsBarcode ? ' It sends the barcode to Open Food Facts.' : '' }}</p>
    </template>
    <section v-else ref="panel" class="fl-panel" tabindex="-1" :aria-labelledby="`${id}-t`">
      <div class="fl-head"><h4 :id="`${id}-t`">Look it up</h4>
        <button type="button" class="linkbtn" @click="hide">Hide</button></div>

      <div class="fl-busy">
        <!-- One line that stays, so that a screen reader hears each change of it. -->
        <p role="status" :class="{ 'fl-problem': state.problem && !state.stopped }">{{ line }}</p>
        <template v-if="state.busy"><span class="fl-secs" aria-hidden="true">{{ seconds }} s</span>
          <button type="button" class="secondary" @click="stop">Stop</button></template>
        <button v-else-if="state.problem && !state.result" type="button" class="linkbtn" @click="free">Try again</button>
      </div>

      <template v-if="state.result">
        <p v-if="weights" class="fl-help">Estimates, and some can be wrong. Compare each with its source and your packet. “Use” only fills in the form.</p>
        <p v-else-if="described" class="fl-help">It can be wrong, so compare it with your packet. “Use” only fills in the form.</p>
        <div v-for="g in here" :key="g.key" class="fl-group">
          <h5 :id="`${id}-${g.key}`" :class="{ 'fl-hidden': g.rows.length === 1 && !described }">{{ g.title }}</h5>
          <p v-if="g.differ" class="fl-caution">These don’t agree. Your packet or your scales can settle it.</p>
          <ul class="fl-rows" :aria-labelledby="`${id}-${g.key}`">
            <li v-for="r in g.rows" :key="r.id" class="fl-row">
              <strong class="fl-says">{{ r.says }}</strong>
              <span v-if="r.also" class="fl-also">{{ r.also }}</span>
              <FoundFrom :found="r.found" />
              <span v-if="r.sources.length > 1" class="fl-also">Also in {{ r.sources.slice(1).map((s) => s.title).join(', ') }}</span>
              <div v-if="now(r).used" class="fl-taken"><strong>In the form, not saved yet.</strong>
                <button :id="`${id}-go-${r.id}`" type="button" class="linkbtn" :aria-label="`Go to it: ${r.says}`" @click="emit('go', r)">Go to it</button>
                <button v-if="now(r).mine" type="button" class="secondary" @click="emit('back')">Put my description back</button></div>
              <button v-else type="button" class="secondary fl-use" :aria-label="`${r.kind === 'description' ? 'Use as description:' : 'Use'} ${r.says}, from ${r.found.title}`"
                      @click="take(r)">{{ r.kind === 'description' && now(r).says ? 'Replace the description' : now(r).says ? `Use instead of ${now(r).says}` : r.kind === 'description' ? 'Use as description' : 'Use' }}</button>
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
.fl-help { margin: 8px 0; font-size: .85rem; }
.fl > .fl-help { color: var(--muted); }
.fl-hidden { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
.fl-busy { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin: 8px 0; }
.fl-busy p { flex: 1 1 180px; margin: 0; font-size: .9rem; }
.fl-secs { min-width: 40px; text-align: right; color: var(--muted); font-size: .9rem; font-variant-numeric: tabular-nums; }
.fl-busy button { min-height: 44px; }
.fl-busy .fl-problem { color: var(--danger-text); }
.fl-group { margin: 16px 0 0; }
.fl-group h5 { margin: 0 0 8px; font-size: .8rem; font-weight: 600; }
.fl-rows { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 8px; margin: 0; padding: 0; list-style: none; }
.fl-row { display: flex; flex-direction: column; gap: 4px; padding: 12px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-sm); overflow-wrap: anywhere; }
.fl-says { font-variant-numeric: tabular-nums; }
.fl-also { font-size: .85rem; color: var(--muted); }
.fl-caution { margin: 0 0 8px; font-size: .85rem; font-weight: 600; color: var(--warning-text); }
.fl-use, .fl-taken { min-height: 44px; margin: auto 0 0; white-space: normal; }
.fl-taken strong { flex: 1 1 100%; }
.fl-taken .secondary { min-height: 44px; white-space: normal; }
.fl-taken .linkbtn { padding-left: 0; text-align: left; }
.fl-taken { display: flex; flex-wrap: wrap; align-items: center; gap: 0 16px; font-size: .9rem; }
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

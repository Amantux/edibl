<script setup>
// Describe a food the list does not have, or edit one. Opens filled in from
// `initial`, so a suggestion can be put in front of someone to check. It saves
// nothing itself: `save(body)` does, and rejects with the server's answer.
import { computed, nextTick, onMounted, ref, useId, watch } from 'vue'
import { api } from '../api'
import { explain } from '../composables/useFoodQueue'
import { asWeight, exact, foodChanges, itemChanges, rowProblem, rowsFrom, slip, summary, volumeName, volumeOf, warning } from '../utils/measure'
import { itemNow, sameFound, withItem } from '../utils/lookup'
import FoodLookup from './FoodLookup.vue'
import FoundFrom from './FoundFrom.vue'
import ItemWeights from './ItemWeights.vue'
import SuggestDescription from './SuggestDescription.vue'

const props = defineProps({
  initial: { type: Object, default: () => ({}) },    // { name, description, measures }
  food: { type: Object, default: null },             // the stored food, when editing
  save: { type: Function, required: true },
  options: { type: Object, default: null },          // measure choices, if already loaded
  subject: { type: Object, default: null },          // what "Look it up" looks up; none hides it
})
// `use`: take a food that is there already. `deleted`: this one is gone.
const emit = defineEmits(['cancel', 'use', 'deleted'])

const start = props.food || props.initial
const measure = start.measures?.find((m) => m.kind === 'volume')
const name = ref(start.name || '')
const description = ref(start.description || '')
const amount = ref(measure?.amount || '1')
const unit = ref(measure?.unit || 'cup')
const weight = ref(measure ? String(measure.weight) : '')
const weightUnit = ref(measure?.weightUnit || 'g')
const similarTo = ref(measure?.similarTo || '')      // '' once the weight is their own
// Can be true without `similarTo`: the food it was copied from may be off the list.
const estimate = ref(!!measure && measure.source !== 'person')
const found = ref(measure?.source === 'found' ? measure.found : null)   // where it was read
const items = ref(rowsFrom(start.items))
let typed = ''                    // their own weight, to go back to
// The weight is optional and takes most of a phone screen, so it opens on request.
const weighing = ref(false)

const choices = ref(props.options)
const id = useId()
const nameBox = ref(null)
onMounted(async () => {
  nameBox.value?.focus()
  // Without the choices the rest of the form still works: the weight is optional.
  if (!choices.value) choices.value = await api.get('/own-foods/measures').catch(() => null)
})

const volumes = computed(() => {
  const list = choices.value?.volumes || []
  return list.some((v) => v.amount === amount.value && v.unit === unit.value) ? list
    : [volumeOf(amount.value, unit.value, { volumes: list }), ...list]
})
const volume = computed(() => volumes.value.find((v) => v.amount === amount.value && v.unit === unit.value && v.ml))
const similar = computed(() => choices.value?.similar.find((s) => s.foodKey === similarTo.value))
const filled = computed(() => ({
  volume: volume.value, weight: weight.value, weightUnit: weightUnit.value, similar: similar.value?.label, estimate: estimate.value }))
const cup = computed(() => choices.value?.volumes.find((v) => v.unit === 'cup' && v.amount === '1'))
const inWords = computed(() => (choices.value ? summary(filled.value, choices.value) : ''))
const doubt = computed(() => (choices.value ? warning(filled.value, choices.value) : ''))
const meant = computed(() => (doubt.value ? slip(filled.value, choices.value) : null))
function useMeant() { weight.value = String(meant.value.weight); weightUnit.value = meant.value.unit; own() }
function own() { similarTo.value = ''; estimate.value = false; found.value = null }

// A copied figure follows the measure; a weight somebody typed is theirs and stays.
function refill() {
  const by = similar.value?.weights[`${amount.value} ${unit.value}`]
  if (by) weight.value = String(by[weightUnit.value])
  else if (estimate.value) { weight.value = ''; own() }   // the figure was for the other measure
}
function pickVolume(v) {
  if (v.amount === amount.value && v.unit === unit.value) return
  amount.value = v.amount; unit.value = v.unit; refill()
}
function pickWeightUnit(u) { if (u !== weightUnit.value) { weightUnit.value = u; refill() } }
function pickSimilar(s) {
  if (similarTo.value === s.foodKey) { own(); weight.value = typed; return }
  if (!similarTo.value) typed = estimate.value ? '' : weight.value
  found.value = null
  similarTo.value = s.foodKey
  estimate.value = true
  refill()
}

// A description put in by a button never costs them their own words: each text they typed
// or changed is kept, newest last, and one button brings it back.
const mine = ref([])
let putIn = ''
function describeAs(text) {
  if (description.value.trim() && description.value !== putIn) mine.value.push(description.value)
  description.value = putIn = text
}
const canPutBack = computed(() => mine.value.length > 0 && description.value !== mine.value.at(-1))
function putBack() {
  const back = mine.value.pop()
  describeAs(back)                 // what they changed since is kept as well
  putIn = ''
  describe.value?.focus()          // the button may be gone
}

// One looked-up number, taken into the form. It is still an estimate.
function take(row) {
  if (row.kind === 'description') { describeAs(row.says); return }
  if (row.kind === 'item') { items.value = withItem(items.value, row, choices.value.items); return }
  amount.value = row.amount
  unit.value = row.unit
  weight.value = String(row.grams)
  weightUnit.value = 'g'
  typed = similarTo.value = ''
  estimate.value = true
  found.value = row.found
}
const describe = ref(null)
const cupPart = ref(null)
const itemPart = ref(null)
function goTo(row) {
  const el = row.kind === 'description' ? describe.value : row.kind === 'item' ? itemPart.value : cupPart.value?.$el || cupPart.value
  el?.scrollIntoView({ block: 'center' })
  el?.focus({ preventScroll: true })
}
function has(row) {
  if (row.kind === 'description') {
    const now = description.value.trim()
    return { used: now === row.says, says: now, mine: canPutBack.value }
  }
  if (row.kind === 'item') return itemNow(items.value, row, choices.value.items)
  const n = asWeight(weight.value)
  return { used: amount.value === row.amount && unit.value === row.unit && n === row.grams && sameFound(found.value, row.found),
    says: n ? `${exact(n)} ${weightUnit.value} for ${volumeName(amount.value, unit.value, choices.value)}` : '' }
}

const busy = ref(false)
const problem = ref('')
const offer = ref(null)           // { food, anyway }: a food that is there already
watch(name, () => { offer.value = null })
const trouble = ref(null)
async function submit(anyway = false) {
  if (busy.value) return
  problem.value = ''
  offer.value = null
  if (!name.value.trim()) { problem.value = 'Give the food a name.'; nameBox.value?.focus(); return }
  if (weight.value.trim() && asWeight(weight.value) === null) {
    problem.value = 'The weight has to be a number above zero, or left blank.'
    return
  }
  problem.value = rowProblem(items.value)
  if (problem.value) return
  busy.value = true
  try {
    const body = {
      name: name.value, description: description.value, anyway,
      items: itemChanges(props.food?.items, items.value),
      measures: weight.value.trim() ? [{
        kind: 'volume', amount: amount.value, unit: unit.value, weight: String(asWeight(weight.value)),
        weightUnit: weightUnit.value, similarTo: similarTo.value || undefined,
        source: found.value ? 'found' : estimate.value ? 'similar' : 'person', found: found.value || undefined }] : [],
    }
    await props.save(props.food ? foodChanges(props.food, body) : body)
  } catch (e) {
    if (e.data?.existing) offer.value = { food: e.data.existing, text: e.message, doubt: e.data.mayNotFit }
    else if (e.data?.similar) offer.value = { food: e.data.similar, text: e.message, anyway: true }
    else problem.value = explain(e)
    await nextTick()
    trouble.value?.scrollIntoView?.({ block: 'nearest' })
  } finally {
    busy.value = false
  }
}

const doomed = ref(null)          // the products a delete would send back
const keep = ref(null)
async function remove(confirm) {
  if (busy.value) return
  busy.value = true
  problem.value = ''
  try {
    const url = `/own-foods/${encodeURIComponent(props.food.foodKey)}`
    const r = await api.del(confirm ? `${url}?confirm=1` : url)
    if (r.deleted) emit('deleted', props.food)
    else {
      doomed.value = r.usedBy
      await nextTick()
      keep.value?.focus()
    }
  } catch (e) {
    problem.value = explain(e)
  } finally {
    busy.value = false
  }
}
const some = (names) => (names.length > 4 ? `${names.slice(0, 3).join(', ')} and ${names.length - 3} more` : names.join(', '))
</script>

<template>
  <div v-if="doomed" class="own" role="alertdialog" :aria-labelledby="`${id}-del`" :aria-describedby="`${id}-what`">
    <h3 :id="`${id}-del`" class="own-title">Delete {{ food.name }}?</h3>
    <p :id="`${id}-what`" class="own-what"><template v-if="doomed.length">{{ some(doomed) }} will no longer be matched, and Edibl will ask about {{ doomed.length === 1 ? 'it' : 'them' }} again.</template>
      <template v-else>No product uses it.</template> This can’t be undone.</p>
    <p v-if="problem" class="own-problem" role="alert">{{ problem }}</p>
    <div class="own-acts">
      <button type="button" class="danger" :disabled="busy" @click="remove(true)">Delete {{ food.name }}</button>
      <button ref="keep" type="button" class="secondary" @click="doomed = null">Keep it</button>
    </div>
  </div>

  <form v-else class="own" novalidate :aria-labelledby="`${id}-title`" @submit.prevent="submit(false)">
    <h3 :id="`${id}-title`" class="own-title">{{ food ? 'Edit your food' : 'Add a food' }}</h3>
    <p v-if="food" class="own-help">Changes apply to every product matched to it.</p>
    <label class="field"><span>Name</span>
      <input ref="nameBox" v-model="name" type="text" maxlength="120" autocomplete="off" required /></label>
    <label class="field"><span>Description (optional)</span>
      <textarea ref="describe" v-model="description" rows="3" maxlength="500" :aria-describedby="`${id}-help`"></textarea></label>
    <button v-if="canPutBack" type="button" class="secondary own-back" @click="putBack">Put my description back</button>
    <p :id="`${id}-help`" class="own-help">What is it, and what is it used for? For example: Korean fermented chilli paste, spicy and a little sweet.</p>
    <SuggestDescription :name="name" :brand="subject?.brand || ''" :now="description" @use="describeAs" />

    <FoodLookup v-if="choices && subject" :subject="subject" :choices="choices" :takes="['description', 'measure', 'item']" :called="name" :adding="!food"
                :elsewhere="{ pack: subject.productId ? 'a pack weight. To use it, open this item in Stock and choose “Pack weight”.' : '' }"
                :now="has" @use="take" @go="goTo" @back="putBack" />
    <div v-if="choices && !weighing" ref="cupPart" tabindex="-1" class="own-closed">
      <p v-if="inWords" class="own-words" role="status"><strong>{{ inWords }}</strong> <FoundFrom v-if="found" :found="found" /></p>
      <button type="button" class="secondary" :aria-expanded="false" @click="weighing = true">{{ inWords ? 'Change the weight' : 'Weigh a cup or spoonful' }}</button>
      <p v-if="!inWords" class="own-help">Optional. Lets Edibl turn cups and spoons into grams.</p>
    </div>
    <fieldset v-else-if="choices" ref="cupPart" tabindex="-1" class="own-measure">
      <legend>How much does a cup or spoonful weigh? (optional)</legend>
      <div class="chips" role="group" aria-label="Measure">
        <button v-for="v in volumes" :key="`${v.amount} ${v.unit}`" type="button" class="pick"
                :aria-pressed="v.amount === amount && v.unit === unit" @click="pickVolume(v)">{{ v.label }}</button>
      </div>
      <p v-if="cup" class="own-help own-sizes">Cups and spoons are US sizes: 1 cup is {{ Math.round(cup.ml) }} ml.</p>
      <template v-if="choices.similar.length">
        <p :id="`${id}-like`" class="own-label">About the same as</p>
        <div class="chips" role="group" :aria-labelledby="`${id}-like`">
          <button v-for="s in choices.similar" :key="s.foodKey" type="button" class="pick"
                  :aria-pressed="s.foodKey === similarTo" @click="pickSimilar(s)">{{ s.label }}</button>
        </div>
      </template>
      <label :for="`${id}-w`" class="own-label">{{ volumeName(amount, unit, choices) }} weighs</label>
      <div class="chips own-weight">
        <input :id="`${id}-w`" v-model="weight" type="text" inputmode="decimal" maxlength="9" autocomplete="off"
               :aria-describedby="`${id}-words`" @input="own" />
        <div class="chips" role="group" aria-label="Weight unit">
          <button v-for="w in choices.weights" :key="w.unit" type="button" class="pick"
                  :aria-pressed="w.unit === weightUnit" @click="pickWeightUnit(w.unit)">{{ w.label }}</button>
        </div>
      </div>
      <p :id="`${id}-words`" class="own-words" role="status">
        <span v-if="doubt" class="own-doubt">{{ doubt }}</span>
        <strong v-else-if="inWords">{{ inWords }}</strong>
        <FoundFrom v-if="found" :found="found" />
        <template v-if="!doubt && !inWords">Weigh a level cup or spoonful, or work it out from the packet. Leave it blank if you don’t know.</template>
      </p>
      <button v-if="meant" type="button" class="secondary own-meant" @click="useMeant">Use {{ meant.text }}</button>
      <p v-if="food && measure" class="own-help">A new weight is used from now on. Stock and history stay as they are.</p>
    </fieldset>

    <div v-if="choices" ref="itemPart" tabindex="-1" class="own-items">
      <ItemWeights v-model="items" :choices="choices" />
      <p v-if="!items.length" class="own-help">Optional. For recipes that count, like “2 cloves” or “1 slice”.</p>
    </div>

    <div ref="trouble">
      <p v-if="problem" class="own-problem" role="alert">{{ problem }}</p>
      <div v-if="offer" class="own-offer" role="alert">
        <p>{{ offer.text }}</p>
        <div v-if="!food" class="own-acts">
          <button type="button" :class="{ secondary: offer.doubt }" :disabled="busy" @click="emit('use', offer.food)">Use {{ offer.food.name }}</button>
          <button v-if="offer.anyway" type="button" class="secondary" :disabled="busy" @click="submit(true)">{{ busy ? 'Saving…' : 'Add mine anyway' }}</button>
        </div>
      </div>
    </div>

    <div class="own-acts">
      <button v-if="food || !offer" type="submit" :disabled="busy">{{ busy ? 'Saving…' : food ? 'Save changes' : 'Add and match' }}</button>
      <button type="button" class="secondary" :disabled="busy" @click="emit('cancel')">Cancel</button>
    </div>
    <button v-if="food" type="button" class="linkbtn own-delete" :disabled="busy" @click="remove(false)">Delete this food</button>
  </form>
</template>

<style scoped>
.own-title { margin: 0 0 12px; font-size: 1.05rem; }
/* 16px: anything smaller makes iOS zoom the page when the field is tapped. */
.own input, .own textarea { font-size: 16px; padding: 12px; }
.own textarea { resize: vertical; }
.own-back { min-height: 44px; margin: 0 0 16px; }
.own-help { margin: -4px 0 16px; font-size: .85rem; color: var(--muted); }
.own-measure { border: 0; border-top: 1px solid var(--border); margin: 0; padding: 16px 0 0; min-width: 0; }
.own-measure legend { float: left; width: 100%; padding: 0; margin: 0 0 8px; font-size: .8rem; font-weight: 600; color: var(--muted); }
.own-measure legend + * { clear: both; }
.chips { display: flex; flex-wrap: wrap; gap: 8px; }
.pick { min-height: 44px; padding: 8px 12px; background: var(--surface); color: var(--text); border: 1px solid var(--border); font-weight: 500; }
.pick:hover { background: var(--surface); }
@media (hover: hover) { .pick:hover { background: var(--surface-2); } }
.pick[aria-pressed="true"] { background: var(--accent-soft); border-color: var(--accent); font-weight: 600; }
.own-label { display: block; margin: 16px 0 8px; font-size: .8rem; font-weight: 600; color: var(--muted); }
.own-weight { flex-wrap: nowrap; }
.own-weight input { flex: 1 1 72px; min-width: 72px; max-width: 120px; font-variant-numeric: tabular-nums; }
.own-weight .chips { flex: none; flex-wrap: nowrap; }
.own-words { margin: 12px 0 16px; font-size: .9rem; color: var(--muted); }
.own-closed { margin-bottom: 16px; }
.own-closed button { min-height: 44px; margin-bottom: 12px; }
.own-items { margin-bottom: 16px; }
.own-closed, .own-measure, .own-items { outline: none; }
.own-items .own-help { margin: 8px 0 0; }
.own-meant { min-height: 44px; margin: -4px 0 16px; }
.own-what { margin: 0 0 16px; overflow-wrap: anywhere; }
.own-words strong { color: var(--text); font-weight: 600; }
.own-doubt { display: block; color: var(--warning-text); font-weight: 600; }
.own-measure .own-help { margin-top: 0; }
.own-measure .own-sizes { margin: 8px 0 0; }
.own-problem { color: var(--danger-text); margin: 0 0 12px; }
.own-offer { margin: 0 0 12px; padding: 12px; background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--radius-sm); }
.own-offer p { margin: 0 0 8px; overflow-wrap: anywhere; }
.own-acts { display: flex; flex-wrap: wrap; gap: 8px; }
.own-acts button { flex: 1 1 130px; min-height: 48px; white-space: normal; overflow-wrap: anywhere; }
.own-delete { display: block; margin: 8px auto 0; min-height: 44px; color: var(--danger-text); }
</style>

<script setup>
// Describe a food the list does not have, or edit one. Opens filled in from
// `initial`, so a suggestion can be put in front of someone to check. It saves
// nothing itself: `save(body)` does, and rejects with the server's answer.
import { computed, nextTick, onMounted, ref, useId } from 'vue'
import { api } from '../api'
import { explain } from '../composables/useFoodQueue'
import { asWeight, summary, volumeName, warning } from '../utils/measure'

const props = defineProps({
  initial: { type: Object, default: () => ({}) },    // { name, description, measures }
  food: { type: Object, default: null },             // the stored food, when editing
  save: { type: Function, required: true },
  options: { type: Object, default: null },          // measure choices, if already loaded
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
    : [{ label: `${amount.value} ${unit.value}`, amount: amount.value, unit: unit.value, ml: null }, ...list]
})
const volume = computed(() => volumes.value.find((v) => v.amount === amount.value && v.unit === unit.value && v.ml))
const similar = computed(() => choices.value?.similar.find((s) => s.foodKey === similarTo.value))
const filled = computed(() => ({
  volume: volume.value, weight: weight.value, weightUnit: weightUnit.value, similar: similar.value?.label }))
const inWords = computed(() => (choices.value ? summary(filled.value, choices.value) : ''))
const doubt = computed(() => (choices.value ? warning(filled.value, choices.value) : ''))

// A copied figure follows the measure; a weight somebody typed is theirs and stays.
function refill() {
  const by = similar.value?.weights[`${amount.value} ${unit.value}`]
  if (by) weight.value = String(by[weightUnit.value])
}
function pickVolume(v) { amount.value = v.amount; unit.value = v.unit; refill() }
function pickWeightUnit(u) { weightUnit.value = u; refill() }
function pickSimilar(s) {
  if (similarTo.value === s.foodKey) { similarTo.value = ''; weight.value = ''; return }
  similarTo.value = s.foodKey
  refill()
}

const busy = ref(false)
const problem = ref('')
const offer = ref(null)           // { food, anyway }: a food that is there already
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
  busy.value = true
  try {
    await props.save({
      name: name.value, description: description.value, anyway,
      measures: weight.value.trim() ? [{
        kind: 'volume', amount: amount.value, unit: unit.value, weight: String(asWeight(weight.value)),
        weightUnit: weightUnit.value, similarTo: similarTo.value || undefined }] : [],
    })
  } catch (e) {
    if (e.data?.existing) offer.value = { food: e.data.existing, text: e.message }
    else if (e.data?.similar) offer.value = { food: e.data.similar, text: e.message, anyway: true }
    else problem.value = explain(e)
    await nextTick()
    trouble.value?.scrollIntoView?.({ block: 'nearest' })
  } finally {
    busy.value = false
  }
}

const doomed = ref(null)          // the products a delete would send back
async function remove(confirm) {
  if (busy.value) return
  busy.value = true
  problem.value = ''
  try {
    const url = `/own-foods/${encodeURIComponent(props.food.foodKey)}`
    const r = await api.del(confirm ? `${url}?confirm=1` : url)
    if (r.deleted) emit('deleted', props.food)
    else doomed.value = r.usedBy
  } catch (e) {
    problem.value = explain(e)
  } finally {
    busy.value = false
  }
}
const some = (names) => (names.length > 4 ? `${names.slice(0, 3).join(', ')} and ${names.length - 3} more` : names.join(', '))
</script>

<template>
  <form class="own" novalidate :aria-labelledby="`${id}-title`" @submit.prevent="submit(false)">
    <h3 :id="`${id}-title`" class="own-title">{{ food ? 'Edit your food' : 'Add a food' }}</h3>
    <label class="field"><span>Name</span>
      <input ref="nameBox" v-model="name" type="text" maxlength="120" autocomplete="off" required /></label>
    <label class="field"><span>Description (optional)</span>
      <textarea v-model="description" rows="3" maxlength="500" :aria-describedby="`${id}-help`"></textarea></label>
    <p :id="`${id}-help`" class="own-help">What is it, and what is it used for? For example: Korean fermented chilli paste, spicy and a little sweet.</p>

    <fieldset v-if="choices" class="own-measure">
      <legend>How much does it weigh? (optional)</legend>
      <div class="chips" role="group" aria-label="Measure">
        <button v-for="v in volumes" :key="`${v.amount} ${v.unit}`" type="button" class="pick"
                :aria-pressed="v.amount === amount && v.unit === unit" @click="pickVolume(v)">{{ v.label }}</button>
      </div>
      <div class="own-weight">
        <label :for="`${id}-w`">{{ volumeName(amount, unit, choices) }} weighs</label>
        <input :id="`${id}-w`" v-model="weight" type="text" inputmode="decimal" maxlength="9" autocomplete="off"
               :aria-describedby="`${id}-words`" @input="similarTo = ''" />
        <div class="chips" role="group" aria-label="Weight unit">
          <button v-for="w in choices.weights" :key="w.unit" type="button" class="pick"
                  :aria-pressed="w.unit === weightUnit" @click="pickWeightUnit(w.unit)">{{ w.label }}</button>
        </div>
      </div>
      <p :id="`${id}-words`" class="own-words" role="status">
        <strong v-if="inWords">{{ inWords }}</strong>
        <span v-if="doubt" class="own-doubt">{{ doubt }}</span>
        <template v-if="!inWords">Weigh a level cup or spoonful, or work it out from the packet. Leave it blank if you don’t know.</template>
      </p>
      <div v-if="choices.similar.length" class="own-similar">
        <p :id="`${id}-like`">No scale? About the same as:</p>
        <div class="chips" role="group" :aria-labelledby="`${id}-like`">
          <button v-for="s in choices.similar" :key="s.foodKey" type="button" class="pick"
                  :aria-pressed="s.foodKey === similarTo" @click="pickSimilar(s)">{{ s.label }}</button>
        </div>
      </div>
      <p v-if="food && measure" class="own-help">A new weight is used from now on. Stock and history stay as they are.</p>
    </fieldset>

    <div ref="trouble">
      <p v-if="problem" class="own-problem" role="alert">{{ problem }}</p>
      <div v-if="offer" class="own-offer" role="alert">
        <p>{{ offer.text }}</p>
        <div class="own-acts">
          <button v-if="!food" type="button" @click="emit('use', offer.food)">Use {{ offer.food.name }}</button>
          <button v-if="offer.anyway" type="button" class="secondary" :disabled="busy" @click="submit(true)">No, add mine</button>
        </div>
      </div>
      <div v-if="doomed" class="own-offer" role="alert">
        <p>Delete {{ food.name }}? <template v-if="doomed.length">{{ some(doomed) }} will have no food, and Edibl will ask about {{ doomed.length === 1 ? 'it' : 'them' }} again.</template>
          <template v-else>No product uses it.</template> This can’t be undone.</p>
        <div class="own-acts">
          <button type="button" class="danger" :disabled="busy" @click="remove(true)">Delete {{ food.name }}</button>
          <button type="button" class="secondary" @click="doomed = null">Keep it</button>
        </div>
      </div>
    </div>

    <div v-if="!doomed" class="own-acts">
      <button type="submit" :disabled="busy" :class="{ secondary: offer }">{{ busy ? 'Saving…' : food ? 'Save changes' : 'Add and match' }}</button>
      <button type="button" class="secondary" :disabled="busy" @click="emit('cancel')">Cancel</button>
    </div>
    <button v-if="food && !doomed" type="button" class="linkbtn own-delete" :disabled="busy" @click="remove(false)">Delete this food</button>
  </form>
</template>

<style scoped>
.own-title { margin: 0 0 12px; font-size: 1.05rem; }
/* 16px: anything smaller makes iOS zoom the page when the field is tapped. */
.own input, .own textarea { font-size: 16px; padding: 12px; }
.own textarea { resize: vertical; }
.own-help { margin: -4px 0 16px; font-size: .85rem; color: var(--muted); }
.own-measure { border: 0; border-top: 1px solid var(--border); margin: 0; padding: 16px 0 0; min-width: 0; }
.own-measure legend { float: left; width: 100%; padding: 0; margin: 0 0 8px; font-size: .8rem; font-weight: 600; color: var(--muted); }
.own-measure legend + * { clear: both; }
.chips { display: flex; flex-wrap: wrap; gap: 8px; }
.pick { min-height: 44px; padding: 8px 12px; background: var(--surface); color: var(--text); border: 1px solid var(--border); font-weight: 500; }
.pick:hover { background: var(--surface); }
@media (hover: hover) { .pick:hover { background: var(--surface-2); } }
.pick[aria-pressed="true"] { background: var(--accent-soft); border-color: var(--accent); font-weight: 600; }
.own-weight { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 12px 0 8px; }
.own-weight input { width: 96px; font-variant-numeric: tabular-nums; }
.own-words { margin: 0 0 16px; min-height: 2.8em; font-size: .9rem; color: var(--muted); }
.own-words strong { color: var(--text); font-weight: 600; }
.own-doubt { display: block; color: var(--warning-text); font-weight: 600; }
.own-similar p { margin: 0 0 8px; font-size: .85rem; color: var(--muted); }
.own-similar { margin-bottom: 16px; }
.own-measure .own-help { margin-top: 0; }
.own-problem { color: var(--danger-text); margin: 0 0 12px; }
.own-offer { margin: 0 0 12px; padding: 12px; background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--radius-sm); }
.own-offer p { margin: 0 0 8px; overflow-wrap: anywhere; }
.own-acts { display: flex; flex-wrap: wrap; gap: 8px; }
.own-acts button { flex: 1 1 130px; min-height: 48px; white-space: normal; overflow-wrap: anywhere; }
.own-delete { display: block; margin: 8px auto 0; min-height: 44px; color: var(--danger-text); }
</style>

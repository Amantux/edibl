<script setup>
// What one clove, slice or egg weighs: a list, with one row open for editing. The
// parent saves; `rows` can hold a half-filled row, which rowProblem() names.
import { computed, nextTick, onMounted, ref, toRaw, useId, watch } from 'vue'
import { itemLine, oneOf, withUnit } from '../utils/measure'
import FoundFrom from './FoundFrom.vue'

const props = defineProps({
  modelValue: { type: Array, required: true },       // [{ item, weight, weightUnit, source }]
  choices: { type: Object, required: true },         // GET /own-foods/measures
  listed: { type: Array, default: () => [] },        // the usual weights, only to offer
  start: { type: Boolean, default: false },          // open an empty row when there is none
})
const emit = defineEmits(['update:modelValue'])

const id = useId()
const open = ref(-1)
const naming = ref(false)          // typing a name that is not one of the common ones
const nameBox = ref(null)
const weightBox = ref(null)
const addButton = ref(null)
const row = computed(() => props.modelValue[open.value])
const others = computed(() => props.modelValue.filter((_, i) => i !== open.value).map((r) => r.item))
// Those with a usual weight first: they are the ones people count this food in.
const common = computed(() => {
  const usual = props.listed.map((l) => l.item)
  return [...usual, ...props.choices.items.filter((i) => !usual.includes(i))].filter((i) => !others.value.includes(i))
})
const offer = computed(() => props.listed.find((l) => l.item === row.value?.item))
const offered = computed(() => offer.value && row.value.source === 'listed'
  && Number(row.value.weight) === offer.value.weight && row.value.weightUnit === offer.value.weightUnit)

let mine = null                    // the list as this component last sent it
function send(rows) { mine = rows; emit('update:modelValue', rows) }
// The form put a looked-up item in: the open row may be another one now, so close it.
watch(() => props.modelValue, (rows) => { if (toRaw(rows) !== mine) open.value = -1 })
function patch(change) {
  send(props.modelValue.map((r, i) => (i === open.value ? { ...r, ...change } : r)))
}
async function add() {
  // An empty row left open is used again instead of stacking up.
  const kept = props.modelValue.filter((r) => r.item || r.weight)
  send([...kept, { item: '', weight: '', weightUnit: 'g', source: 'person' }])
  open.value = kept.length
  naming.value = false
  await nextTick()
  document.getElementById(`${id}-ed`)?.focus()
}
onMounted(() => { if (props.start && !props.modelValue.length) add() })
async function change(i) {
  open.value = i
  naming.value = !props.choices.items.includes(props.modelValue[i].item)
  await nextTick()
  weightBox.value?.focus()
}
async function remove(i) {
  send(props.modelValue.filter((_, n) => n !== i))
  open.value = -1
  await nextTick()
  addButton.value?.focus()
}
// A weight belongs to the thing it was given for, so another name starts blank.
function pick(item) {
  naming.value = false
  if (item !== row.value.item) patch({ item, weight: '', source: 'person' })
}
async function other() {
  naming.value = true
  patch({ item: '', weight: '', source: 'person' })
  await nextTick()
  nameBox.value?.focus()
}
</script>

<template>
  <div class="iw" tabindex="-1">
    <ul v-if="modelValue.length" class="iw-list">
      <template v-for="(r, i) in modelValue" :key="i">
        <li v-if="i !== open" class="iw-row"><span class="iw-said"><strong>{{ itemLine(r) || r.item }}</strong>
            <FoundFrom v-if="r.source === 'found' && r.found" :found="r.found" /></span>
          <button type="button" class="linkbtn" :aria-label="`Change the weight of ${oneOf(r.item)}`" @click="change(i)">Change</button>
          <button type="button" class="linkbtn quiet" :aria-label="`Remove the weight of ${oneOf(r.item)}`" @click="remove(i)">Remove</button></li>
      </template>
    </ul>
    <div v-if="row" :id="`${id}-ed`" class="iw-edit" tabindex="-1" role="group" aria-label="Weight per item">
      <p :id="`${id}-what`" class="iw-label">Which item?</p>
      <div class="chips" role="group" :aria-labelledby="`${id}-what`">
        <button v-for="c in common" :key="c" type="button" class="pick" :aria-pressed="!naming && c === row.item" @click="pick(c)">{{ c }}</button>
        <button type="button" class="pick" :aria-pressed="naming" @click="other">something else</button>
      </div>
      <label v-if="naming" class="field iw-name"><span>What is it called?</span>
        <input ref="nameBox" type="text" maxlength="40" autocomplete="off" placeholder="wedge" :value="row.item"
               @input="patch({ item: $event.target.value })" /></label>
      <template v-if="row.item.trim()">
        <label :for="`${id}-w`" class="iw-label">Weight of {{ oneOf(row.item) === 'One' ? 'one' : oneOf(row.item) }}</label>
        <div class="chips iw-weight">
          <input :id="`${id}-w`" ref="weightBox" type="text" inputmode="decimal" maxlength="9" autocomplete="off" :value="row.weight"
                 @input="patch({ weight: $event.target.value, source: 'person' })" />
          <div class="chips" role="group" aria-label="Weight unit">
            <button v-for="w in choices.weights" :key="w.unit" type="button" class="pick"
                    :aria-pressed="w.unit === row.weightUnit" @click="patch(withUnit(row, w.unit))">{{ w.label }}</button>
          </div>
        </div>
        <button v-if="offer && !offered" type="button" class="secondary iw-offer"
                @click="patch({ weight: String(offer.weight), weightUnit: offer.weightUnit, source: 'listed' })">
          Use about {{ offer.weight }} {{ offer.weightUnit }}, {{ offer.size ? `usual for a ${offer.size} one` : 'the usual weight' }}</button>
        <p v-if="itemLine(row)" class="iw-words" role="status"><strong>{{ itemLine(row) }}.</strong></p>
      </template>
      <button v-if="row.item.trim()" type="button" class="linkbtn quiet" @click="remove(open)">Remove this item</button>
    </div>
    <button v-if="!row || itemLine(row)" ref="addButton" type="button" class="secondary iw-add" @click="add">
      {{ modelValue.length ? 'Add another item' : 'Add an item weight, like a clove' }}</button>
  </div>
</template>

<style scoped>
.iw-list { list-style: none; margin: 0 0 8px; padding: 0; }
.iw-row { display: flex; flex-wrap: wrap; align-items: center; gap: 0 16px; font-size: .9rem; }
.iw-said { flex: 1 1 160px; min-width: 0; overflow-wrap: anywhere; }
.iw-row strong { font-weight: 600; }
.iw { outline: none; }
.iw .linkbtn { min-height: 44px; }
.iw .quiet { color: var(--muted); }
.iw-edit { outline: none; padding-top: 4px; }
.iw-label { display: block; margin: 12px 0 8px; font-size: .8rem; font-weight: 600; color: var(--muted); }
.iw-name { margin-top: 12px; }
/* 16px: anything smaller makes iOS zoom the page when the field is tapped. */
/* A stronger edge than the buttons beside it, which are the same size and shape. */
.iw input { font-size: 16px; padding: 12px; border-color: var(--muted); }
.chips { display: flex; flex-wrap: wrap; gap: 8px; }
.pick { min-height: 44px; padding: 8px 12px; background: var(--surface); color: var(--text); border: 1px solid var(--border); font-weight: 500; }
.pick:hover { background: var(--surface); }
@media (hover: hover) { .pick:hover { background: var(--surface-2); } }
.pick[aria-pressed="true"] { background: var(--accent-soft); border-color: var(--accent); font-weight: 600; }
.iw-weight { flex-wrap: nowrap; }
.iw-weight input { flex: 1 1 72px; min-width: 72px; max-width: 120px; font-variant-numeric: tabular-nums; }
.iw-weight .chips { flex: none; flex-wrap: nowrap; }
.iw-offer { min-height: 44px; margin-top: 8px; white-space: normal; }
.iw-words { margin: 12px 0 0; font-size: .9rem; }
.iw-add { min-height: 44px; }
</style>

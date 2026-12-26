<script setup>
// Two small forms in a product's details that save weights: what one item of its
// food weighs, and what one pack of the product holds. `save(body)` stores it.
import { computed, onMounted, ref, useId } from 'vue'
import { api } from '../api'
import { explain } from '../composables/useFoodQueue'
import { asWeight, exact, itemChanges, packLine, rowProblem, rowsFrom } from '../utils/measure'
import { itemNow, sameFound, withItem } from '../utils/lookup'
import FoodLookup from './FoodLookup.vue'
import FoundFrom from './FoundFrom.vue'
import ItemWeights from './ItemWeights.vue'

const props = defineProps({
  kind: { type: String, required: true },            // 'items' | 'pack'
  food: { type: Object, default: null },             // for items: { name, items, listedItems }
  pack: { type: Object, default: null },
  second: { type: Boolean, default: false },         // opened to answer about its second barcode
  unit: { type: String, default: '' },               // what the stock is counted in
  subject: { type: Object, required: true },         // what "Look it up" looks up
  save: { type: Function, required: true },
})
defineEmits(['cancel'])

const id = useId()
const choices = ref(null)
const problem = ref('')
const busy = ref(false)
const box = ref(null)
async function load() {
  problem.value = ''
  try { choices.value = await api.get('/own-foods/measures') } catch (e) { problem.value = explain(e) }
}
onMounted(() => { box.value?.focus(); load() })

const rows = ref(rowsFrom(props.food?.items))

const packs = computed(() => [...(choices.value?.packs || []), 'count']
  .concat(props.pack && props.pack.unit !== 'count' && !choices.value?.packs.includes(props.pack.unit) ? [props.pack.unit] : []))
const unit = ref(props.pack?.unit || '')
const stocked = computed(() => (packs.value.includes(props.unit) ? props.unit : ''))
const chosen = computed(() => unit.value || stocked.value)
const net = ref(props.pack?.net == null ? '' : String(props.pack.net))
const drained = ref(props.pack?.drained == null ? '' : String(props.pack.drained))
const weightUnit = ref(props.pack?.weightUnit || 'g')
const boxes = { net, drained }
const found = ref({ net: null, drained: null, ...props.pack?.found })      // where each was read
const packed = computed(() => ({ unit: chosen.value, net: asWeight(net.value), drained: asWeight(drained.value), weightUnit: weightUnit.value, found: found.value }))
// An estimate is a figure in one unit, so with another it goes blank (measure.withUnit).
function pickWeightUnit(u) {
  if (u === weightUnit.value) return
  weightUnit.value = u
  for (const k of ['net', 'drained']) if (found.value[k]) { boxes[k].value = ''; found.value[k] = null }
}

// One looked-up number, taken into the form. It is still an estimate.
const inUnit = (row) => Number((row.grams / choices.value.weights.find((w) => w.unit === weightUnit.value).grams).toFixed(2))
function take(row) {
  if (row.kind === 'item') { rows.value = withItem(rows.value, row, choices.value.items); return }
  // Into an empty form in grams, as it was read; beside a weight in ounces, in ounces.
  if (!net.value.trim() && !drained.value.trim()) weightUnit.value = 'g'
  boxes[row.pack].value = String(inUnit(row))
  found.value[row.pack] = row.found
}
const netBox = ref(null)
const drainedBox = ref(null)
const itemPart = ref(null)
function goTo(row) {
  const el = row.kind === 'item' ? itemPart.value?.$el : (row.pack === 'net' ? netBox : drainedBox).value
  el?.scrollIntoView({ block: 'center' })
  el?.focus({ preventScroll: true })
}
function has(row) {
  if (row.kind === 'item') return itemNow(rows.value, row, choices.value.items)
  const n = asWeight(boxes[row.pack].value)
  return { used: n === inUnit(row) && sameFound(found.value[row.pack], row.found), says: n ? `${exact(n)} ${weightUnit.value}` : '' }
}

function body() {
  if (props.kind === 'items') {
    const blank = !rows.value.some((r) => r.item.trim() || r.weight.trim())
    problem.value = blank && !props.food.items.length ? 'Choose an item first, or cancel.' : rowProblem(rows.value)
    return { items: itemChanges(props.food.items, rows.value) }
  }
  const bad = [net.value, drained.value].some((w) => w.trim() && asWeight(w) === null)
  if (bad) problem.value = 'A weight has to be a number above zero, or left blank.'
  else if (!chosen.value && (net.value.trim() || drained.value.trim())) problem.value = 'Choose what you buy it in, like a tin.'
  else if (packed.value.net && packed.value.drained > packed.value.net) problem.value = 'The drained weight can’t be more than the net weight.'
  const text = (n) => (n === null ? '' : String(n))
  return { unit: chosen.value, net: text(packed.value.net), drained: text(packed.value.drained), weightUnit: weightUnit.value, found: found.value }
}
async function submit() {
  if (busy.value) return
  problem.value = ''
  const sent = body()
  if (problem.value) return
  busy.value = true
  try { await props.save(sent) } catch (e) { problem.value = explain(e) } finally { busy.value = false }
}
</script>

<template>
  <form ref="box" class="wf" tabindex="-1" novalidate :aria-labelledby="`${id}-t`" @submit.prevent="submit">
    <h4 :id="`${id}-t`" class="wf-title">{{ kind === 'items' ? 'How much does one item weigh?' : 'How much does one pack weigh?' }}</h4>
    <template v-if="kind === 'items'">
      <p class="wf-help wf-food">{{ food.name }}</p>
      <p class="wf-help">For recipes that count, like “2 cloves” or “1 slice”. It applies to every product that is this food. For a whole tin or packet, use the pack weight instead.</p>
      <FoodLookup v-if="choices" :subject="subject" :choices="choices" :takes="['item']" :now="has" @use="take" @go="goTo"
                  :elsewhere="{ measure: 'a cup or spoon weight (only a food you add yourself can have one).', pack: 'a pack weight (it goes under “Pack weight” in these details).' }" />
      <ItemWeights v-if="choices" ref="itemPart" v-model="rows" start :choices="choices" :listed="food.listedItems" />
    </template>
    <template v-else>
      <p v-if="second" class="wf-second">This changes the weight of every {{ subject.name }}, also the ones you already have. If this pack is another size, add it as its own product instead: scan it again, put the size in the name, and then remove this one.</p>
      <p class="wf-help">It’s on the label.{{ second ? '' : ' This is for this product only: another brand’s tin can differ.' }}</p>
      <template v-if="choices">
        <p :id="`${id}-in`" class="wf-label">What do you buy it in?</p>
        <div class="chips" role="group" :aria-labelledby="`${id}-in`">
          <button v-for="p in packs" :key="p" type="button" class="pick" :aria-pressed="p === chosen" @click="unit = p">{{ p === 'count' ? 'single item' : p }}</button>
        </div>
        <div class="wf-pair">
          <label class="field"><span>Net weight</span>
            <input ref="netBox" v-model="net" type="text" @input="found.net = null" inputmode="decimal" maxlength="9" autocomplete="off" /></label>
          <label class="field"><span>Drained weight (optional)</span>
            <input ref="drainedBox" v-model="drained" type="text" @input="found.drained = null" inputmode="decimal" maxlength="9" autocomplete="off" :aria-describedby="`${id}-d`" /></label>
        </div>
        <div class="chips" role="group" aria-label="Weight unit">
          <button v-for="w in choices.weights" :key="w.unit" type="button" class="pick" :aria-pressed="w.unit === weightUnit" @click="pickWeightUnit(w.unit)">{{ w.label }}</button>
        </div>
        <p :id="`${id}-d`" class="wf-help wf-after">Drained is without the liquid. Recipes in grams use it. A whole one, like “1 tin”, counts as its net weight.</p>
        <FoodLookup class="wf-look" :subject="subject" :choices="choices" :takes="['pack']" :now="has" @use="take" @go="goTo"
                    :elsewhere="{ measure: 'a cup or spoon weight (it goes with the food, under “Matched food”).', item: 'the weight of one item (it goes with the food, under “Matched food”).' }" />
        <p v-if="packLine(packed)" class="wf-words" role="status"><strong>{{ packLine(packed) }}.</strong>
          <template v-for="k in ['net', 'drained']" :key="k"><FoundFrom v-if="found[k] && packed[k]" :label="k === 'net' ? 'Net weight' : 'Drained weight'" :found="found[k]" /></template></p>
      </template>
    </template>
    <p v-if="problem" class="wf-problem" role="alert">{{ problem }}
      <button v-if="!choices" type="button" class="linkbtn" @click="load">Try again</button></p>
    <div class="wf-acts">
      <button type="submit" :disabled="busy || !choices">{{ busy ? 'Saving…' : 'Save' }}</button>
      <button type="button" class="secondary" :disabled="busy" @click="$emit('cancel')">Cancel</button>
    </div>
  </form>
</template>

<style scoped>
.wf { outline: none; }
.wf-title { margin: 0 0 8px; font-size: 1.05rem; overflow-wrap: anywhere; }
.wf-second { margin: 0 0 12px; font-size: .9rem; }
.wf-help { margin: 0 0 12px; font-size: .85rem; color: var(--muted); }
.wf-after { margin-top: 12px; }
.wf-look { margin-bottom: 12px; }
.wf-food { margin-top: -4px; font-weight: 600; overflow-wrap: anywhere; }
.wf-label { margin: 0 0 8px; font-size: .8rem; font-weight: 600; color: var(--muted); }
.wf input { font-size: 16px; padding: 12px; border-color: var(--muted); }
.wf-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 0 12px; margin-top: 16px; align-items: end; }
.chips { display: flex; flex-wrap: wrap; gap: 8px; }
.pick { min-height: 44px; padding: 8px 12px; background: var(--surface); color: var(--text); border: 1px solid var(--border); font-weight: 500; }
.pick:hover { background: var(--surface); }
@media (hover: hover) { .pick:hover { background: var(--surface-2); } }
.pick[aria-pressed="true"] { background: var(--accent-soft); border-color: var(--accent); font-weight: 600; }
.wf-words { margin: 0 0 12px; font-size: .9rem; }
.wf-problem { color: var(--danger-text); margin: 12px 0 0; }
.wf-acts { display: flex; gap: 8px; margin-top: 16px; }
.wf-acts button { flex: 1 1 130px; min-height: 48px; }
</style>

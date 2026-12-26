<script setup>
// One product's food, in its details: what it is, and a way to choose, change,
// confirm or clear it. The parent owns `picking` so it can hide its other actions
// while the picker is open.
import { computed, nextTick, ref, watch } from 'vue'
import { api } from '../api'
import { ui } from '../ui'
import { dataChanged } from '../live'
import { explain, resume } from '../composables/useFoodQueue'
import FoodPicker from './FoodPicker.vue'
import FoundFrom from './FoundFrom.vue'
import { itemLine, packLine } from '../utils/measure'
import OtherNames from './OtherNames.vue'
import OwnFoodForm from './OwnFoodForm.vue'
import WeightForm from './WeightForm.vue'

const props = defineProps({
  product: { type: Object, required: true },
  picking: { type: Boolean, default: false },
  unit: { type: String, default: '' },                // what this stock is counted in
})
const emit = defineEmits(['update:picking'])

const identity = ref(null)
const failed = ref(false)
const busy = ref(false)
const saving = ref('')
const form = ref(false)           // the picker is showing its add or edit form
const panel = ref('')             // 'food', 'items', 'names' or 'pack': the form open instead of the picker
watch(() => props.picking, (open) => { if (!open) { form.value = false; panel.value = '' } })

// What "Look it up" is about, for the forms here.
// (A stock list has no barcodes, and "Look it up" says when it sends one.)
const full = computed(() => ({ ...props.product, barcode: identity.value?.barcode }))
const subject = computed(() => ({ productId: full.value.id, name: full.value.name, brand: full.value.brand, barcode: full.value.barcode }))
const packButton = ref(null)
let unsure = []                   // the adds that got no reply; one may have landed

const url = (id) => `/products/${id}/food-identity`
async function load() {
  const id = props.product.id
  failed.value = false
  try {
    const r = await api.get(`${url(id)}?suggest=1`)
    if (id === props.product.id) identity.value = r     // the sheet may have moved on
  } catch (e) {
    if (id === props.product.id) failed.value = true
  }
}
watch(() => props.product.id, () => { identity.value = null; unsure = []; load() }, { immediate: true })

async function save(send, message, inForm = false) {
  if (busy.value) return
  busy.value = true
  const id = props.product.id
  try {
    const { undo } = await send(url(id))
    emit('update:picking', false)
    dataChanged()
    ui.toast(message, { action: { label: 'Undo', run: async () => {
      try { await api.post(`${url(id)}/undo`, undo); dataChanged(); await load() }
      catch (e) { ui.error(explain(e)); await load() }
    } } })
    await load()
  } catch (e) {
    if (inForm) throw e       // the form is open and says why
    ui.error(explain(e))
    await load()       // show what is really stored: someone else's answer, or ours
  } finally {
    busy.value = false
    saving.value = ''
  }
}
function choose(food) {
  saving.value = food.foodKey
  return save((u) => api.put(u, { foodKey: food.foodKey, expected: identity.value.state }),
    `${props.product.name} is now ${food.name}.`)
}
async function sendAdd(u, body) {
  const expected = identity.value.state
  try {
    return await api.post(`${u}/own`, { ...body, expected, earlier: unsure })
  } catch (e) {
    if (!e?.status || e.status >= 500) unsure = [body, ...unsure]
    if (!unsure.length || !e?.data?.yours) throw e
    return { undo: { ...await resume(e.data, body, unsure), restore: expected } }
  }
}
const add = (body) => save((u) => sendAdd(u, body), `${props.product.name} is now ${body.name.trim()}.`, true)
function openPanel(which) {
  panel.value = which
  emit('update:picking', true)     // the parent hides its other actions
}
async function edit(body) {
  await api.put(`/own-foods/${encodeURIComponent(identity.value.foodKey)}`, body)
  await changed()
}
async function changed() {
  await load()                     // before closing, or the old weights show for a moment
  if (panel.value) emit('update:picking', false)
  dataChanged()
}
const named = () => { load(); dataChanged() }
async function saveItems(body) {
  await api.put(`/foods/${encodeURIComponent(identity.value.foodKey)}/item-weights`, body)
  await changed()
}
async function savePack(body) {
  await api.put(`/products/${props.product.id}/pack-weight`, body)
  await changed()
}
async function packFits() {
  busy.value = true
  try { await api.post(`/products/${props.product.id}/pack-weight/confirm`) }
  catch (e) { ui.error(explain(e)) }
  finally { busy.value = false }
  await load()
  await nextTick()
  packButton.value?.focus()        // the button that was tapped is gone
}
const dismiss = () => save((u) => api.post(`${u}/dismiss`, { expected: identity.value.state }),
  `${props.product.name}: nothing fits. Edibl won’t ask again.`)
const clear = () => save((u) => api.del(`${u}?expected=${encodeURIComponent(JSON.stringify(identity.value.state))}`),
  `Cleared the food for ${props.product.name}.`)
</script>

<template>
  <section class="pf" aria-label="Matched food">
    <h3 class="pf-title">{{ panel === 'pack' ? 'Pack weight' : panel === 'names' ? 'Other names' : 'Matched food' }}</h3>
    <WeightForm v-if="panel === 'items'" kind="items" :food="identity.food" :subject="subject" :save="saveItems" @cancel="emit('update:picking', false)" />
    <WeightForm v-else-if="panel === 'pack'" kind="pack" :pack="identity?.packWeight" :second="identity?.remembered?.pack === 'otherBarcode'" :subject="subject" :unit="unit" :save="savePack" @cancel="emit('update:picking', false)" />
    <OtherNames v-else-if="panel === 'names'" :food="identity.food" :changed="named" @done="emit('update:picking', false)" />
    <OwnFoodForm v-else-if="panel === 'food'" :food="identity.food" :subject="subject" :save="edit"
                 @cancel="emit('update:picking', false)" @deleted="changed" />
    <template v-else-if="picking">
      <p v-if="identity?.food" class="muted now">Now: {{ identity.food.name }}</p>
      <FoodPicker :product="full" :suggestions="identity?.suggestions" :strong="identity?.strong" :withheld="identity?.withheld" :matched-on="identity?.matchedOn"
                  :disabled="busy" :saving="saving" :add="add"
                  @choose="choose" @form="form = $event" @changed="changed" />
      <div v-if="!form" class="row back">
        <button type="button" class="secondary" @click="emit('update:picking', false)">Back</button>
        <button v-if="!identity?.dismissed" type="button" class="secondary" :disabled="busy" @click="dismiss">{{ identity?.suggestions?.length ? 'None of these' : identity?.withheld ? 'Stop asking' : 'Nothing fits' }}</button></div>
    </template>

    <p v-else-if="failed" class="pf-line">
      <span class="pf-text muted">Food: couldn’t be loaded.</span>
      <button type="button" class="linkbtn" @click="load">Try again</button></p>
    <p v-else-if="!identity" class="pf-line"><span class="pf-text muted">Food: loading…</span></p>
    <p v-else-if="!identity.available && !identity.food" class="pf-line">
      <span class="pf-text muted">Food: {{ identity.foodKey
        ? 'chosen, but the list of foods isn’t loaded, so it can’t be shown.'
        : 'the list of foods isn’t loaded, so one can’t be chosen.' }}</span>
      <!-- The way out of a wrong choice must not depend on the list that made it. -->
      <button v-if="identity.foodKey" type="button" class="linkbtn quiet" :disabled="busy" @click="clear">Clear</button></p>
    <p v-else class="pf-line">
      <span class="pf-text" :class="{ wide: identity.food?.own }">
        <template v-if="identity.status === 'current'">Food: <strong>{{ identity.food.name }}</strong>
          <span v-if="identity.food.own" class="pf-own">Added by you<template v-if="identity.food.description">. {{ identity.food.description }}</template><span v-for="m in identity.food.measures" :key="m.kind" class="pf-own">{{ m.name }} {{ m.source === 'person' ? 'weighs' : 'is about' }} {{ m.weight }} {{ m.weightUnit }}<FoundFrom v-if="m.found" :found="m.found" /></span></span>
          <span v-if="identity.food.otherNames?.length" class="pf-own">You also call it {{ identity.food.otherNames.map((n) => `“${n.name}”`).join(', ') }}</span>
          <span v-for="i in identity.food.items" :key="i.item" class="pf-own">{{ itemLine(i) }}<FoundFrom v-if="i.found" :found="i.found" /></span></template>
        <template v-else-if="identity.status === 'stale'">Food: <strong>{{ identity.food.name }}</strong>.
          <span class="pf-why">The list of foods has changed since this was chosen, so it isn’t used until you confirm it.</span></template>
        <template v-else-if="identity.status === 'unknown'">Food: not chosen.
          <span class="pf-why">The one chosen before is no longer in the list of foods.</span></template>
        <template v-else>Food: {{ identity.dismissed ? 'none of the listed foods fit' : 'not chosen' }}</template>
        <span v-if="identity.remembered?.food" class="pf-own">Remembered from this barcode.</span>
      </span>
      <span class="pf-acts">
        <button v-if="identity.status === 'stale'" type="button" class="linkbtn" :disabled="busy"
                @click="choose({ foodKey: identity.foodKey, name: identity.food.name })">Confirm again</button>
        <button type="button" class="linkbtn" :disabled="busy" @click="emit('update:picking', true)">
          {{ identity.status === 'none' || identity.status === 'unknown' ? 'Choose' : 'Change food' }}</button>
        <button v-if="identity.food?.own" type="button" class="linkbtn" :disabled="busy" @click="openPanel('food')">Edit this food</button>
        <button v-else-if="identity.status === 'current'" type="button" class="linkbtn" :disabled="busy" @click="openPanel('items')">{{ identity.food.items.length ? 'Change item weights' : 'Add item weight' }}</button>
        <button v-if="identity.status === 'current'" type="button" class="linkbtn" :disabled="busy" @click="openPanel('names')">{{ identity.food.otherNames?.length ? 'Change other names' : 'Add another name' }}</button>
        <button v-if="identity.foodKey" type="button" class="linkbtn quiet" :disabled="busy" @click="clear">Clear</button>
      </span>
    </p>
    <p v-if="!picking && identity" class="pf-line">
      <span class="pf-text"><template v-if="identity.packWeight">{{ packLine(identity.packWeight) }}<template v-for="k in ['net', 'drained']" :key="k"><FoundFrom v-if="identity.packWeight.found?.[k]" :label="k === 'net' ? 'Net weight' : 'Drained weight'" :found="identity.packWeight.found[k]" /></template><span v-if="identity.remembered?.pack" class="pf-ask">{{ identity.remembered.pack === 'otherBarcode' ? 'This weight is from another barcode. Is this pack the same size?' : 'Remembered from this barcode. Same size pack?' }}</span></template><template v-else>Pack weight: not given</template></span>
      <span class="pf-acts"><button v-if="identity.remembered?.pack" type="button" class="linkbtn" :disabled="busy" @click="packFits">Same size</button><button ref="packButton" type="button" class="linkbtn" :aria-label="identity.packWeight ? 'Change the pack weight' : 'Add a pack weight'" @click="openPanel('pack')">{{ identity.packWeight ? 'Change' : 'Add' }}</button></span></p>
  </section>
</template>

<style scoped>
.pf { margin: 24px 0 12px; }
/* Its own heading, like the allergen panel's above it: without one, "Food: Honey"
   straight under "What this contains" reads as an allergen. */
.pf-title { margin: 0 0 4px; font-size: .78rem; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }
.now { margin: 0 0 12px; }
.pf-line { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 16px; margin: 0; font-size: .9rem; }
.pf-text { flex: 1 1 180px; min-width: 0; }
.pf-why, .pf-own { color: var(--muted); }
.pf-ask { display: block; }
.pf-text.wide { flex-basis: 100%; }
.pf-own { display: block; overflow-wrap: anywhere; white-space: pre-line; }
.pf-acts { display: flex; flex-wrap: wrap; gap: 0 16px; }
.pf-line .linkbtn { min-height: 44px; min-width: 44px; text-align: left; }
.pf-line .linkbtn:last-child { text-align: right; }
.pf-line .quiet { color: var(--muted); }
.back { margin-top: 12px; }
</style>

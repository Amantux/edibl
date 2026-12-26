<script setup>
// Choose a reference food: the suggestions first, a search for everything else.
// Used by the "Match foods" screen and by an item's details in Stock. It only
// emits `choose`, and only from a tap; the parent saves. A food the list lacks can be
// added (`add`, given by the parent, creates it and matches in one step), and the
// household's own foods edited; the form then takes the picker's place.
import { computed, nextTick, ref, useId } from 'vue'
import { api } from '../api'
import { explain } from '../composables/useFoodQueue'
import OwnFoodForm from './OwnFoodForm.vue'
import { foodLabel } from '../utils/foodLabel'
import { useFoodSearch } from '../composables/useFoodSearch'

const props = defineProps({
  suggestions: { type: Array, default: () => [] },   // [{ foodKey, name }]
  strong: { type: Boolean, default: false },          // the first is the one clear match
  withheld: { type: Boolean, default: false },        // none, because of what the name says
  matchedOn: { type: String, default: '' },           // part of the name was not understood
  skippable: { type: Boolean, default: false },
  disabled: { type: Boolean, default: false },
  offline: { type: Boolean, default: false },
  saving: { type: String, default: '' },              // foodKey being saved
  add: { type: Function, required: true },            // (body) => Promise
  product: { type: Object, default: null },           // { id, name, brand?, barcode? }
})
// `form`: whether the form is open. `changed`: (foodKey, food or null if deleted).
const emit = defineEmits(['choose', 'form', 'changed'])
const { query, results, status, more, retry } = useFoodSearch()
const labelId = useId()
// `unavailable` too: the household's own foods are found without the list.
const foods = computed(() => (status.value === 'idle' ? props.suggestions : results.value))

const form = ref(null)            // { food } to edit, { initial } to add
const trouble = ref('')
const addButton = ref(null)
function open(what) { trouble.value = ''; form.value = what; emit('form', true) }
async function close() {
  form.value = null
  emit('form', false)
  await nextTick()
  addButton.value?.focus()
}
const typed = computed(() => (status.value === 'idle' ? '' : query.value.trim()))
// Another food's form is about that food, not about the product being matched.
const subject = computed(() => (form.value?.food ? { foodKey: form.value.food.foodKey, name: form.value.food.name }
  : props.product && { productId: props.product.id, name: props.product.name, brand: props.product.brand, barcode: props.product.barcode }))
const startAdding = () => open({ initial: { name: typed.value } })
async function startEditing(f) {
  try { open({ food: await api.get(`/own-foods/${encodeURIComponent(f.foodKey)}`) }) }
  catch (e) { trouble.value = e?.status === 404 ? 'That food was deleted.' : explain(e) }
}
async function saveForm(body) {
  if (!form.value.food) return props.add(body)
  const food = await api.put(`/own-foods/${encodeURIComponent(form.value.food.foodKey)}`, body)
  changed(food.foodKey, food)
}
function changed(key, food) {
  emit('changed', key, food)
  if (status.value !== 'idle') retry()
  close()
}
function use(food) { close(); emit('choose', food) }
</script>

<template>
  <OwnFoodForm v-if="form" :food="form.food" :initial="form.initial" :subject="subject" :save="saveForm"
               @cancel="close" @use="use" @deleted="changed($event.foodKey, null)" />
  <div v-else class="picker">
    <label class="field search"><span>What food is this?</span>
      <input v-model="query" type="search" maxlength="80" autocomplete="off"
        autocapitalize="off" enterkeyhint="search" placeholder="Search for a food"
        aria-label="What food is this? Search for a food" :disabled="offline" /></label>

    <div class="p-status" role="status">
      <template v-if="status === 'loading'">Searching…</template>
      <template v-else-if="status === 'ready' && !results.length">
        Nothing called “{{ query.trim() }}”. Try one plain word for it, without the brand, or add it.</template>
      <template v-else-if="status === 'unavailable'">
        The list of foods isn’t loaded, so search is unavailable.</template>
      <template v-else-if="status === 'error'">
        Search didn’t work. <button type="button" class="linkbtn" @click="retry">Try again</button></template>
      <template v-else-if="status === 'idle' && !suggestions.length && withheld">
        Edibl isn’t sure what this is, so it isn’t suggesting anything. {{ skippable ? 'Search, add your own, or skip for now.' : 'Search, or add your own.' }}</template>
      <template v-else-if="status === 'idle' && !suggestions.length">
        No suggestions for this one. Search for the kind of food, not the brand, or add your own.</template>
    </div>

    <p v-if="status === 'idle' && foods.length && matchedOn" class="p-note">
      <strong>Matched on “{{ matchedOn }}” only</strong>, not the rest of the name. Check that it’s the same food.</p>
    <p v-if="foods.length" :id="labelId" class="f-label">
      {{ status === 'idle' ? 'Suggestions' : 'Results' }}: tap one to save it</p>
    <ul v-if="foods.length" class="foods" :aria-labelledby="labelId">
      <li v-for="(f, i) in foods" :key="f.foodKey" class="f-row">
        <button type="button" class="food" :disabled="disabled" :title="f.name"
                @click="emit('choose', f)">
          <span class="f-main">{{ f.own ? f.name : foodLabel(f.name).main }}<span
            v-if="f.own ? f.description : foodLabel(f.name).rest" class="f-rest" :class="{ clip: f.own }">{{ f.own ? f.description : foodLabel(f.name).rest }}</span>
            <span v-if="f.own" class="f-own">Added by you</span>
            <span v-if="f.called" class="f-own">You also call it “{{ f.called }}”</span>
            <span v-if="f.before && status === 'idle'" class="f-own">Chosen before for {{ f.before }}</span></span>
          <span v-if="saving === f.foodKey" class="f-tag">Saving…</span>
          <span v-else-if="strong && i === 0 && status === 'idle'" class="f-tag">Closest match</span>
        </button>
        <button v-if="f.own" type="button" class="secondary f-edit" :disabled="disabled"
                :aria-label="`Edit ${f.name}`" @click="startEditing(f)">Edit</button>
      </li>
    </ul>
    <p v-if="status === 'ready' && more" class="p-status">There are more. Add a word to narrow it down, like “whole milk”.</p>
    <p v-if="trouble" class="f-trouble" role="alert">{{ trouble }}</p>
    <button ref="addButton" type="button" class="f-add" :class="{ secondary: status !== 'ready' || foods.length }" :disabled="disabled" @click="startAdding">
      {{ typed ? `Add “${typed}”` : 'Add a food' }}</button>
  </div>
</template>

<style scoped>
.search { margin-bottom: 8px; }
/* 16px: anything smaller makes iOS zoom the page when the field is tapped. */
.search input { font-size: 16px; padding: 12px; }
.search input:disabled { opacity: .5; }
.p-status { color: var(--muted); font-size: .9rem; }
.p-status:not(:empty) { padding: 4px 0 8px; }
/* Not muted: with an allergy, this is the line that matters most. */
.p-note { margin: 8px 0; padding: 12px; font-size: .9rem; color: var(--text);
  background: var(--warn-soft); border: 1px solid var(--border); border-radius: var(--radius); }
.foods { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }
.food { display: flex; align-items: center; gap: 12px; width: 100%; min-height: 52px;
  padding: 8px 12px; text-align: left; white-space: normal; color: var(--text);
  background: var(--surface); border: 1px solid var(--border); }
/* On a touch screen :hover sticks to the last place tapped, which would mark one of
   the NEXT product's foods as if it were already picked. Only a real pointer gets it. */
.food:hover { background: var(--surface); }
@media (hover: hover) { .food:hover:not(:disabled) { background: var(--surface-2); } }
.food:active:not(:disabled) { background: var(--accent-soft); }
.f-main { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.f-label { margin: 8px 0; font-size: .8rem; font-weight: 600; color: var(--muted); }
/* Full-strength text: this half is what tells two cheddars apart. */
.f-rest { display: block; font-weight: 400; font-size: .9rem; }
.clip { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2; overflow: hidden; }
.f-own { display: block; font-size: .78rem; font-weight: 600; color: var(--muted); }
.f-row { display: flex; gap: 8px; }
.f-edit { flex: none; min-width: 60px; }
.f-add { width: 100%; min-height: 48px; margin-top: 8px; white-space: normal; overflow-wrap: anywhere; }
.f-trouble { color: var(--danger-text); margin: 8px 0 0; }
.f-tag { flex: none; font-size: .78rem; font-weight: 600; color: var(--muted); }
</style>

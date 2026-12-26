<script setup>
// Choose a reference food: the suggestions first, a search for everything else.
// Used by the "Match foods" screen and by an item's details in Stock. It only
// emits `choose`, and only from a tap; the parent saves.
import { computed, useId } from 'vue'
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
})
const emit = defineEmits(['choose'])
const { query, results, status, more, retry } = useFoodSearch()
const labelId = useId()
const foods = computed(() => ({ idle: props.suggestions, ready: results.value })[status.value] || [])
</script>

<template>
  <div class="picker">
    <label class="field search"><span>What food is this?</span>
      <input v-model="query" type="search" maxlength="80" autocomplete="off"
        autocapitalize="off" enterkeyhint="search" placeholder="Search for a food"
        aria-label="What food is this? Search for a food" :disabled="offline" /></label>

    <div class="p-status" role="status">
      <template v-if="status === 'loading'">Searching…</template>
      <template v-else-if="status === 'ready' && !results.length">
        Nothing called “{{ query.trim() }}”. Try one plain word for it, without the brand.</template>
      <template v-else-if="status === 'unavailable'">
        The list of foods isn’t loaded, so search is unavailable.</template>
      <template v-else-if="status === 'error'">
        Search didn’t work. <button type="button" class="linkbtn" @click="retry">Try again</button></template>
      <template v-else-if="status === 'idle' && !suggestions.length && withheld">
        Edibl isn’t sure what this is, so it isn’t suggesting anything. Search{{ skippable ? ', or skip for now.' : ' for it instead.' }}</template>
      <template v-else-if="status === 'idle' && !suggestions.length">
        No suggestions for this one. Search for the kind of food, not the brand.</template>
    </div>

    <p v-if="status === 'idle' && foods.length && matchedOn" class="p-note">
      <strong>Matched on “{{ matchedOn }}” only</strong>, not the rest of the name. Check that it’s the same food.</p>
    <p v-if="foods.length" :id="labelId" class="f-label">
      {{ status === 'idle' ? 'Suggestions' : 'Results' }}: tap one to save it</p>
    <ul v-if="foods.length" class="foods" :aria-labelledby="labelId">
      <li v-for="(f, i) in foods" :key="f.foodKey">
        <button type="button" class="food" :disabled="disabled" :title="f.name"
                @click="emit('choose', f)">
          <span class="f-main">{{ foodLabel(f.name).main }}<span
            v-if="foodLabel(f.name).rest" class="f-rest">{{ foodLabel(f.name).rest }}</span></span>
          <span v-if="saving === f.foodKey" class="f-tag">Saving…</span>
          <span v-else-if="strong && i === 0 && status === 'idle'" class="f-tag">Closest match</span>
        </button>
      </li>
    </ul>
    <p v-if="status === 'ready' && more" class="p-status">There are more. Add a word to narrow it down, like “whole milk”.</p>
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
.f-tag { flex: none; font-size: .78rem; font-weight: 600; color: var(--muted); }
</style>

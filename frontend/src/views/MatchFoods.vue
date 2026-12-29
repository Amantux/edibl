<script setup>
// "Match foods": say which reference food each product is, one product at a time.
// The flow and its states live in useFoodQueue; this only draws them.
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import FoodPicker from '../components/FoodPicker.vue'
import { useFoodQueue } from '../composables/useFoodQueue'

const q = useFoodQueue()
const { state, current, busy, armed, problem, last, answered, skipped, left } = q

const saving = ref('')
async function choose(food) {
  saving.value = food.foodKey
  try { await q.choose(food) } finally { saving.value = '' }
}

const form = ref(false)            // the add or edit form has taken the picker's place
watch(current, (now, was) => { if (now?.product.id !== was?.product.id) form.value = false })

const online = ref(navigator.onLine)
const setOnline = () => { online.value = navigator.onLine }
onMounted(() => {
  window.addEventListener('online', setOnline)
  window.addEventListener('offline', setOnline)
  q.start()
})
onUnmounted(() => {
  window.removeEventListener('online', setOnline)
  window.removeEventListener('offline', setOnline)
})

const locked = computed(() => !!busy.value || !armed.value || !online.value)
// With nothing listed there is no "these" to say none of.
const noneLabel = computed(() => current.value?.suggestions.length ? 'None of these'
  : current.value?.withheld ? 'Stop asking' : 'Nothing fits')
const facts = computed(() => {
  const i = current.value
  if (!i) return ''
  return [i.product.brand, i.inStock ? 'in stock' : 'used up',
    i.uses ? `used ${i.uses === 1 ? 'once' : `${i.uses} times`} in 3 months` : '',
  ].filter(Boolean).join(' · ')
})
const lastText = computed(() => {
  const l = last.value
  if (!l) return ''
  const name = l.item.product.name
  if (l.kind === 'choose') return `${name} is matched to ${l.food.name}.`
  if (l.kind === 'dismiss') return `${name}: nothing fits. Edibl won’t ask again.`
  if (l.kind === 'skip') return `Skipped ${name}.`
  if (l.kind === 'taken') return `${name} was already answered on another device, so that was kept.`
  return `${name} was deleted, so there is nothing to match.`
})

// The card is replaced in place, so a keyboard or screen-reader user has to be
// taken to the new one. Not on the first card: arriving is not a change.
const heading = ref(null)
let shown = false
watch(current, async (c) => {
  if (!c) return
  if (shown) { await nextTick(); heading.value?.focus({ preventScroll: true }) }
  shown = true
})
</script>

<template>
  <div class="mf">
    <router-link to="/review" class="mf-back">‹ Review</router-link>
    <div class="page-head">
      <h1>Match foods</h1>
      <span v-if="state === 'card' || (state === 'loading' && left)" class="badge">{{ left }} left</span>
    </div>
    <!-- One slot: why you are here, then what you just did. Same place and height, so
         the card never moves, and Undo is always on screen. -->
    <div class="mf-slot" role="status">
      <template v-if="last">
        <span>{{ lastText }}</span>
        <button v-if="last.undo || last.kind === 'skip'" class="secondary sm"
                :disabled="!!busy || state === 'loading' || (last.kind !== 'skip' && !online)"
                @click="q.undo">{{ busy === 'undo' ? 'Undoing…' : 'Undo' }}</button>
      </template>
      <span v-else>Tell Edibl what each product is. Recipes match your stock better, and weights come out right.</span>
    </div>

    <p v-if="!online" class="mf-note" role="status">You’re offline. You can carry on when the connection is back; nothing is lost.</p>

    <div v-if="state === 'loading'" class="card mf-card" aria-busy="true">
      <span class="sr-only" role="status">Loading…</span>
      <div class="sk sk-title"></div><div class="sk sk-line"></div>
      <div v-for="n in 4" :key="n" class="sk sk-food"></div>
    </div>

    <div v-else-if="state === 'unavailable'" class="card empty">
      <h2>Matching isn’t available</h2>
      <p>Edibl’s list of foods didn’t load, so there is nothing to match against. Your stock is unaffected.
        If trying again doesn’t help, restart the Edibl add-on in Home Assistant, or ask whoever looks after it.</p>
      <button class="secondary" @click="q.retry">Try again</button>
    </div>

    <div v-else-if="state === 'error'" class="card empty">
      <h2>Couldn’t load the next product</h2>
      <p>Everything you’ve chosen so far is saved.</p>
      <button @click="q.retry">Try again</button>
    </div>

    <div v-else-if="state === 'done'" class="card empty">
      <template v-if="skipped.size">
        <h2>{{ skipped.size === 1 ? 'Only the one you skipped is left' : `Only the ${skipped.size} you skipped are left` }}</h2>
        <p>They’ll be here next time too.</p>
        <button class="secondary" @click="q.start">Go through {{ skipped.size === 1 ? 'it' : 'them' }} now</button>
      </template>
      <template v-else>
        <h2>{{ answered ? 'All done' : 'Nothing to match' }}</h2>
        <p>Every food you have in stock or used lately has an answer. While something is in stock you can change its food there, from its ⋯ menu.</p>
        <router-link to="/stock">Go to Stock</router-link>
      </template>
    </div>

    <div v-else class="card mf-card">
      <h2 ref="heading" tabindex="-1">{{ current.product.name }}</h2>
      <p class="muted mf-facts">{{ facts }}</p>
      <div v-if="current.status === 'stale'" class="mf-reason">
        <p>You chose <strong>{{ current.current?.name }}</strong>, but the list of foods has changed since. Edibl won’t use it until you confirm it or choose another.</p>
        <button class="secondary" :disabled="locked" @click="choose(current.current)">Confirm {{ current.current?.name }}</button>
      </div>
      <p v-else-if="current.status === 'unknown'" class="mf-reason">
        The food chosen before is no longer in the list. Choose another.</p>

      <!-- Keyed, so a search typed for one product never carries into the next. -->
      <FoodPicker :key="current.product.id" :product="current.product" :suggestions="current.suggestions" :strong="current.strong" :withheld="current.withheld" :matched-on="current.matchedOn" skippable
                  :disabled="locked" :offline="!online" :saving="saving" :add="q.add"
                  @choose="choose" @form="form = $event" @changed="q.foodChanged" />

      <p v-if="problem" class="mf-problem" role="alert">{{ problem }}</p>
      <!-- With no suggestion the food may well be there to search for, so the
           choice that stops Edibl asking must not be the obvious one. -->
      <div v-if="!form" class="mf-acts">
        <button class="secondary" :disabled="locked" @click="q.dismiss">{{ busy === 'dismiss' ? 'Saving…' : noneLabel }}</button>
        <button :class="{ secondary: !current.withheld }" :disabled="!!busy || !armed" @click="q.skip">Skip for now</button>
      </div>
      <p v-if="!form" class="muted mf-hint">“{{ noneLabel }}” means Edibl won’t ask about this product again. If you skip, it asks again next time.</p>
    </div>

    <p v-if="problem && state !== 'card'" class="mf-problem" role="alert">{{ problem }}</p>
  </div>
</template>

<style scoped>
.mf { max-width: 560px; }
.mf-back { display: inline-block; padding: 4px 0 8px; font-size: .9rem; }
.page-head { margin-bottom: 4px; }
.mf-slot { display: flex; align-items: center; gap: 12px; min-height: 48px; margin: 0 0 12px; color: var(--muted); }
.mf-slot span { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.mf-slot button { flex: none; min-height: 44px; padding: 8px 16px; }
.mf-card h2 { font-size: 1.25rem; margin: 0; overflow-wrap: anywhere; }
.mf-card h2:focus { outline: none; }
.mf-facts { margin: 4px 0 16px; font-size: .9rem; }
.mf-reason { margin: 0 0 16px; }
.mf-reason p { margin: 0 0 8px; }
.mf-reason button { width: 100%; min-height: 48px; white-space: normal; }
.mf-acts { display: flex; gap: 8px; margin-top: 16px; }
.mf-acts button { flex: 1; min-height: 48px; }
.mf-hint { margin: 8px 0 0; font-size: .85rem; }
.mf-problem { color: var(--danger-text); margin: 12px 0 0; }
.mf-note { background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 8px 12px; margin: 0 0 16px; }
.empty h2 { color: var(--text); }
.sk { background: var(--surface-2); border-radius: var(--radius-sm); animation: pulse 1.4s ease-in-out infinite; }
.sk-title { height: 24px; width: 55%; } .sk-line { height: 14px; width: 40%; margin: 12px 0 24px; }
.sk-food { height: 52px; margin-bottom: 8px; }
@keyframes pulse { 50% { opacity: .5; } }
</style>

<style>
/* Not scoped: the chat button belongs to the app shell. On a phone it sits exactly
   where "Skip for now" lands, under the thumb, so a miss would open the chat. Hidden
   on this one screen; an open chat stays open and can still be closed. */
@media (max-width: 720px) {
  .app-shell:has(.mf) .fab:not(.open) { display: none; }
}
</style>

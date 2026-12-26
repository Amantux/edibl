<script setup>
// What else the household calls a food. Each name is saved or removed at once, and both
// can be undone the same way. A name that means another food is refused by the server,
// which says which; the text stays so that it can be changed.
import { computed, nextTick, onMounted, ref } from 'vue'
import { api } from '../api'
import { ui } from '../ui'
import { explain } from '../composables/useFoodQueue'

const props = defineProps({
  food: { type: Object, required: true },
  // Not an event: Undo is still there after this form is closed, and events are not.
  changed: { type: Function, required: true },
})
const emit = defineEmits(['done'])

const names = ref(props.food.otherNames || [])
const ideas = ref([])             // FoodCore's own other names for it
const text = ref('')
const trouble = ref('')
const busy = ref(false)
const box = ref(null)
const url = `/foods/${encodeURIComponent(props.food.foodKey)}/names`
const offered = computed(() => ideas.value.filter((i) => !names.value.some((n) => n.name.toLowerCase() === i.toLowerCase())))

onMounted(async () => {
  try { const r = await api.get(url); names.value = r.names; ideas.value = r.ideas }
  catch (e) { /* the names are there already; ideas are only an extra */ }
})
async function send(work) {
  if (busy.value) return false
  busy.value = true
  trouble.value = ''
  try { names.value = (await work()).names; props.changed(); return true }
  catch (e) { trouble.value = explain(e); return false }
  finally { busy.value = false }
}
async function add(name) {
  if (!name.trim()) { trouble.value = 'Type a name first.'; box.value?.focus(); return }
  const typed = name === text.value
  if (await send(() => api.post(url, { name })) && typed) text.value = ''
  await nextTick()
  box.value?.focus()
}
async function undo(name) {
  try { names.value = (await api.post(url, { name })).names; props.changed() }
  catch (e) { ui.error(explain(e)) }
}
async function remove(n) {
  if (!await send(() => api.del(`${url}/${n.id}`))) return
  ui.toast(`${props.food.name} is no longer called “${n.name}”.`,
    { action: { label: 'Undo', run: () => undo(n.name) } })
  await nextTick()
  box.value?.focus()
}
</script>

<template>
  <div class="on">
    <p class="on-what">Food: <strong>{{ food.name }}</strong></p>
    <p class="on-why">Search, recipes and receipts will find it by these names too. They never change what Edibl says it contains.</p>
    <ul v-if="names.length" class="on-list" aria-label="Other names">
      <li v-for="n in names" :key="n.id" class="on-row"><span class="on-name">{{ n.name }}</span>
        <button type="button" class="linkbtn" :disabled="busy" :aria-label="`Remove the name ${n.name}`" @click="remove(n)">Remove</button></li>
    </ul>
    <form @submit.prevent="add(text)">
      <label class="field"><span>What else do you call it?</span>
        <input ref="box" v-model="text" type="text" maxlength="60" autocomplete="off" enterkeyhint="done"
               :aria-invalid="!!trouble" :aria-describedby="trouble ? 'on-trouble' : undefined" @input="trouble = ''" /></label>
      <p v-if="trouble" id="on-trouble" class="on-trouble" role="alert">{{ trouble }}</p>
      <template v-if="offered.length">
        <p id="on-ideas" class="on-label">Suggested names. Choose one to add it</p>
        <div class="on-ideas" role="group" aria-labelledby="on-ideas">
          <button v-for="i in offered" :key="i" type="button" class="secondary" :disabled="busy" @click="add(i)">{{ i }}</button></div>
      </template>
      <div class="row on-acts">
        <button type="submit" :disabled="busy">{{ busy ? 'Saving…' : 'Add name' }}</button>
        <button type="button" class="secondary" @click="emit('done')">Done</button></div>
    </form>
  </div>
</template>

<style scoped>
.on-what { margin: 0 0 4px; overflow-wrap: anywhere; }
.on-why { margin: 0 0 12px; font-size: .9rem; color: var(--muted); }
.on-list { list-style: none; margin: 0 0 12px; padding: 0; }
.on-row { display: flex; align-items: center; gap: 16px; border-bottom: 1px solid var(--border); }
.on-name { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.on-row .linkbtn { min-height: 44px; min-width: 44px; }
/* 16px: anything smaller makes iOS zoom the page when the field is tapped. */
.on input { font-size: 16px; padding: 12px; }
.on-trouble { margin: 8px 0 0; font-size: .9rem; color: var(--danger-text); }
.on-label { margin: 12px 0 8px; font-size: .8rem; font-weight: 600; color: var(--muted); }
.on-ideas { display: flex; flex-wrap: wrap; gap: 8px; }
.on-ideas button, .on-acts button { min-height: 44px; }
.on-acts { margin-top: 24px; }
</style>

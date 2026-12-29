<script setup>
// "You have Moo Whole Milk. Does it count as milk?" with its two answers. What Edibl takes
// for another food is only named, with a way to count it all the same. A yes to something
// that differs in a claim or an allergen shows a sentence, and takes a second yes.
import { nextTick, ref } from 'vue'
import { answer, moving, pressed, saving } from '../composables/useSameFood'

const props = defineProps({
  need: { type: String, required: true },
  near: { type: Array, required: true },       // the server's `nearMatches`
  message: { type: String, default: '' },      // said when there is nothing to ask
})
const emit = defineEmits(['answered'])
const root = ref(null)
const warned = ref(null)                       // { product, warning }
const busy = ref('')                           // which button is being saved

async function say(event, product, counts, accepted) {
  if (!pressed(event)) return
  busy.value = product.productId + counts
  const got = await answer(product, props.need, counts, accepted)
  busy.value = ''
  show(got.warning ? { product, warning: got.warning } : null)
  if (got === 'saved') emit('answered', counts)
}
// The pressed button is gone. The focus goes to the text and not to the next button, or a
// second Enter would answer that one.
function show(warning) {
  warned.value = warning
  nextTick(() => root.value?.focus())
}
// "No" to the sentence about another food changes nothing: it did not count before either.
function refuse(event) {
  if (warned.value.product.question) say(event, warned.value.product, false)
  else if (pressed(event)) show(null)
}
const label = (product, counts, text) => busy.value === product.productId + counts ? 'Saving…' : text
</script>

<template>
  <!-- aria-disabled, not disabled: that would take the focus away and say nothing. -->
  <div ref="root" class="asks" tabindex="-1" role="group" :aria-label="warned ? warned.warning : `Does it count as ${need}?`">
    <div v-if="warned" class="ask">
      <p class="warn">{{ warned.warning }}</p>
      <div class="acts">
        <button type="button" class="secondary" :aria-disabled="moving || saving" @click="refuse">{{ label(warned.product, false, 'No') }}</button>
        <button type="button" class="secondary" :aria-disabled="moving || saving" @click="say($event, warned.product, true, warned.warning)">{{ label(warned.product, true, 'Yes, count it') }}</button></div>
    </div>
    <template v-else-if="near.some((n) => n.question)">
      <div v-for="n in near.filter((x) => x.question).slice(0, 3)" :key="n.productId" class="ask" role="group" :aria-label="n.question">
        <p>{{ n.question }}</p>
        <div class="acts">
          <button type="button" class="secondary" :aria-disabled="moving || saving" @click="say($event, n, false)">{{ label(n, false, 'No') }}</button>
          <button type="button" class="secondary" :aria-disabled="moving || saving" @click="say($event, n, true)">{{ label(n, true, 'Yes') }}</button></div>
      </div>
    </template>
    <div v-else class="ask">
      <p v-if="message">{{ message }}</p>
      <button v-for="n in near.slice(0, 3)" :key="n.productId" type="button" class="linkbtn" :aria-disabled="moving || saving"
              @click="say($event, n, true)">{{ label(n, true, near.length > 1 ? `Count ${n.name} as ${need}` : 'Count it anyway') }}</button>
    </div>
  </div>
</template>

<style scoped>
.asks:focus { outline: none; }
.asks:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; }
.ask { margin-top: 4px; font-size: .9rem; }
.ask p { margin: 0; color: var(--muted); overflow-wrap: anywhere; }
.ask .warn { color: var(--text); }
/* Far enough apart that a thumb cannot take one for the other. */
.acts { display: flex; gap: 16px; margin: 8px 0; }
.acts button { min-height: 44px; min-width: 72px; }
.linkbtn { display: block; min-height: 44px; text-align: left; }
[aria-disabled="true"] { opacity: .5; }
</style>

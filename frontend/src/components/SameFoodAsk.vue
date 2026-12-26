<script setup>
// "You have Moo Whole Milk. Does it count as milk?" with its two answers. What Edibl takes
// for another food is only named, with a way to count it all the same. A yes to something
// that differs in a claim or an allergen shows a sentence, and takes a second yes.
import { ref } from 'vue'
import { answer, waiting } from '../composables/useSameFood'

const props = defineProps({
  need: { type: String, required: true },
  near: { type: Array, required: true },       // the server's `nearMatches`
  message: { type: String, default: '' },      // said when there is nothing to ask
})
const emit = defineEmits(['answered'])
const warned = ref(null)                       // { product, warning }

async function say(product, counts, accepted) {
  const got = await answer(product, props.need, counts, accepted)
  warned.value = got.warning ? { product, warning: got.warning } : null
  if (got === 'saved') emit('answered', counts)
}
// "No" to the sentence about another food changes nothing: it did not count before either.
function refuse() {
  if (warned.value.product.question) say(warned.value.product, false)
  else warned.value = null
}
</script>

<template>
  <div v-if="warned" class="ask" role="alert">
    <p class="warn">{{ warned.warning }}</p>
    <div class="acts">
      <button type="button" class="secondary" :disabled="waiting" @click="refuse">No</button>
      <button type="button" class="secondary" :disabled="waiting" @click="say(warned.product, true, warned.warning)">Yes, count it</button></div>
  </div>
  <template v-else-if="near.some((n) => n.question)">
    <div v-for="n in near.filter((x) => x.question)" :key="n.productId" class="ask">
      <p>{{ n.question }}</p>
      <div class="acts">
        <button type="button" class="secondary" :disabled="waiting" @click="say(n, false)">No</button>
        <button type="button" class="secondary" :disabled="waiting" @click="say(n, true)">Yes</button></div>
    </div>
  </template>
  <div v-else class="ask">
    <p v-if="message">{{ message }}</p>
    <button v-for="n in near.slice(0, 3)" :key="n.productId" type="button" class="linkbtn" :disabled="waiting"
            @click="say(n, true)">{{ near.length > 1 ? `Count ${n.name} as ${need}` : 'Count it anyway' }}</button>
  </div>
</template>

<style scoped>
.ask { margin-top: 4px; font-size: .9rem; }
.ask p { margin: 0; color: var(--muted); overflow-wrap: anywhere; }
.ask .warn { color: var(--text); }
/* Far enough apart that a thumb cannot take one for the other. */
.acts { display: flex; gap: 16px; margin: 8px 0; }
.acts button { min-height: 44px; min-width: 72px; }
.linkbtn { display: block; min-height: 44px; text-align: left; }
</style>

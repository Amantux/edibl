<script setup>
// Under a provider form (see utils/aiConnection): an address an earlier version saved
// without its provider, then why the saved API key is not used.
defineProps({ note: Object, olderUrl: String, busy: Boolean })
defineEmits(['confirm', 'use-url', 'skip-url'])
</script>

<template>
  <div v-if="note || olderUrl" class="muted" style="font-size:.8rem;margin-bottom:10px">
    <p v-if="olderUrl" style="margin:0 0 4px">An earlier version saved the address {{ olderUrl }} without
      its provider, so it is not used. Is it for this provider?
      <button type="button" class="secondary sm" @click="$emit('use-url')">Yes, fill it in</button>
      <button type="button" class="ghost sm" @click="$emit('skip-url')">No, don't use it</button></p>
    <p v-if="note" style="margin:0">{{ note.text }}
      <button v-if="note.confirm" type="button" class="secondary sm" :disabled="busy"
        @click="$emit('confirm')">{{ note.confirm }}</button></p>
  </div>
</template>

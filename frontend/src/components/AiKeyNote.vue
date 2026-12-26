<script setup>
// Under a provider form: why the saved API key is not used (see utils/aiConnection
// keyNote), and an address an earlier version saved without its provider.
defineProps({ note: Object, olderUrl: String, busy: Boolean })
defineEmits(['confirm', 'use-url'])
</script>

<template>
  <div v-if="note || olderUrl" class="muted" style="font-size:.8rem;margin-bottom:10px">
    <p v-if="note" style="margin:0 0 4px">{{ note.text }}
      <button v-if="note.confirm" type="button" class="secondary sm" :disabled="busy"
        @click="$emit('confirm')">{{ note.confirm }}</button></p>
    <p v-if="olderUrl" style="margin:0">An earlier version saved the address {{ olderUrl }} without
      its provider, so it is not used.
      <button type="button" class="secondary sm" @click="$emit('use-url')">Fill it in</button></p>
  </div>
</template>

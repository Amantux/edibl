<script setup>
// Persistent warning for the Data page's AI card, shown while the owner-level
// plain-HTTP LAN opt-in (EDIBL_LLM_ALLOW_INSECURE_LAN, surfaced as
// allowInsecureLan by GET /assistant/settings) is on. There is nothing to
// toggle here: it is an add-on option / env var, read-only from the UI, so the
// banner is shown whenever the flag is true — independent of the saved URL or
// any transient save/error message.
defineProps({ allowInsecureLan: { type: Boolean, default: false } })
</script>

<template>
  <!-- Same callout shape as the token/key boxes in HomeAssistant.vue and
       Database.vue, tinted with the app's existing warning tokens instead. -->
  <div v-if="allowInsecureLan" role="status"
    style="border:1px solid var(--warning);border-radius:8px;padding:10px 12px;margin-bottom:12px;background:var(--warn-soft);color:var(--warning-text)">
    Plain HTTP is allowed on your local network; prompts and keys travel unencrypted.
  </div>
</template>
<script setup>
// First-run guidance for the chat widget (ChatAssistant.vue), shown only while
// AI features are disabled: GET /assistant/config returns enabled:false plus a
// `setup` guidance string (the backend's SETUP_MESSAGE, served as cfg.setup).
//
// The single configuration surface is the Settings page (route /settings ->
// Data.vue), so this card does exactly two things: surface that guidance and
// offer a one-tap deep link there. It must NOT rebuild the provider form — the
// guidance copy comes from the backend so it cannot drift from the chat error
// replies. The internal v-if keeps the component self-contained (and therefore
// SSR-testable): it renders nothing once `enabled` is true.
defineProps({
  // Guidance text from the backend (cfg.setup). Empty/absent until config loads
  // or on a failed load; the deep link still renders so there is always a way in.
  setup: { type: String, default: '' },
  // Whether AI features are enabled. The notice is shown only while false.
  enabled: { type: Boolean, default: false },
})
</script>

<template>
  <div v-if="!enabled" class="ai-setup-notice" role="note">
    <p v-if="setup" class="muted">🔌 {{ setup }}</p>
    <a class="open-settings" href="#/settings">Open AI settings →</a>
  </div>
</template>

<style scoped>
.ai-setup-notice { display: flex; flex-direction: column; gap: 10px; }
.muted { color: var(--muted); font-size: .85rem; line-height: 1.45; margin: 0; }
.open-settings {
  align-self: flex-start; text-decoration: none; cursor: pointer;
  border: 1px solid var(--accent); color: var(--accent); background: transparent;
  border-radius: 999px; padding: 6px 14px; font-size: .82rem; font-weight: 600;
  transition: background .12s ease, transform .12s ease;
}
.open-settings:hover { background: rgba(47,158,68,.15); transform: translateY(-1px); }
@media (prefers-reduced-motion: reduce) { .open-settings { transition: none !important; } }
</style>
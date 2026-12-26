<script setup>
// Where a looked-up number was read, and what to be careful about. Text only: a page's
// title is a stranger's.
import { host, webLink } from '../utils/lookup'

defineProps({
  found: { type: Object, required: true },           // { title, url, quote, caution }
  label: { type: String, default: '' },              // which number, when there are two
})
</script>

<template>
  <span class="ff"><span v-if="label" class="ff-label">{{ label }}</span>
    <span v-for="c in found.caution" :key="c" class="ff-caution">Check: {{ c }}</span>
    <span v-if="found.quote" class="ff-quote">“{{ found.quote }}”</span>
    <span class="ff-from">From <a v-if="webLink(found.url)" :href="webLink(found.url)" target="_blank" rel="noopener noreferrer">{{ found.title }} ({{ host(found.url) }})</a><template v-else>{{ found.title }}</template></span></span>
</template>

<style scoped>
.ff { display: block; font-size: .85rem; font-weight: 400; overflow-wrap: anywhere; }
.ff > span { display: block; }
.ff-label { margin-top: 8px; font-weight: 600; }
.ff-caution { font-weight: 600; color: var(--warning-text); }
/* Room for a finger, without pushing the lines apart. */
.ff a { padding: 12px 0; text-decoration: underline; }
</style>

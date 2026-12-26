<script setup>
// A quiet way in to "Match foods". Shows nothing at zero, when no reference foods
// are loaded, or when the count cannot be read: a hint is never worth an error.
import { onMounted, ref } from 'vue'
import { api } from '../api'

const count = ref(0)
onMounted(async () => {
  try { count.value = (await api.get('/products/food-queue?limit=0')).total || 0 } catch { /* stay quiet */ }
})
</script>

<template>
  <div v-if="count" class="card prompt">
    <div class="p-text">
      <strong>{{ count === 1 ? '1 product isn’t' : `${count} products aren’t` }} matched to a food yet</strong>
      <p class="muted">Tell Edibl what each one is. Recipes match your stock better, and weights come out right.</p>
    </div>
    <router-link to="/match-foods" class="btn secondary">Match foods</router-link>
  </div>
</template>

<style scoped>
.prompt { display: flex; align-items: center; gap: 16px; margin-top: 16px; }
.p-text { flex: 1; min-width: 0; }
.p-text p { margin: 4px 0 0; }
.btn { flex: none; background: var(--surface); color: var(--text); border: 1px solid var(--border); }
.btn:hover { background: var(--surface-2); }
@media (max-width: 560px) {
  .prompt { flex-direction: column; align-items: stretch; gap: 12px; }
  .btn { text-align: center; padding: 12px; }
}
</style>

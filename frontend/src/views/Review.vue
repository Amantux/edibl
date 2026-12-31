<script setup>
import { ref, onMounted } from 'vue'
import { api } from '../api'
import { dataChanged } from '../live'
import { ui } from '../ui'
import MatchFoodsPrompt from '../components/MatchFoodsPrompt.vue'

const categorize = ref([])
const clusters = ref([])
const loading = ref(true)
const failed = ref(false)

async function load() {
  loading.value = true
  failed.value = false
  try {
    categorize.value = (await api.get('/suggestions?kind=categorize')).items || []
    clusters.value = (await api.get('/suggestions?kind=cluster')).items || []
  } catch (e) {
    failed.value = true
    ui.error(e.message || 'Could not load suggestions.')
  } finally { loading.value = false }
}
const acting = ref([])
const isActing = (id) => acting.value.includes(id)
function drop(s, list) { list.value = list.value.filter(x => x.id !== s.id) }
async function accept(s, list) {
  if (isActing(s.id)) return
  acting.value = [...acting.value, s.id]
  try {
    const r = await api.post(`/suggestions/${s.id}/accept`)
    dataChanged()
    drop(s, list)
    // Undo via the global toast, mirroring useToss.tossLot: one-shot flag
    // because the toast renderer cannot disable the action button (the undo
    // endpoint is idempotent server-side anyway; the flag just prevents the
    // duplicate request). No list reload after undo — undo restores product
    // fields this page does not show, and resolved rows never appear here.
    let undone = false
    ui.toast(`Applied “${r.label}”.`, {
      action: {
        label: 'Undo',
        run: async () => {
          if (undone) return
          undone = true
          try {
            await api.post(`/suggestions/${s.id}/undo`)
            ui.success('Undone.')
          } catch (e) {
            if (e.status === 409 && e.data && e.data.error === 'changed_since_accept') {
              // A product was edited since the accept — offer an explicit
              // overwrite (force) instead of silently applying it.
              ui.toast('Item changed since — undo anyway?', {
                action: {
                  label: 'Undo anyway',
                  run: async () => {
                    try {
                      await api.post(`/suggestions/${s.id}/undo`, { force: true })
                      ui.success('Undone.')
                    } catch (e2) { ui.error(e2.message || 'Undo failed.') }
                  },
                },
              })
            } else {
              ui.error(e.message || 'Undo failed.')
            }
          }
        },
      },
    })
  }
  catch (e) { ui.error(e.message || 'Could not apply.') }
  finally { acting.value = acting.value.filter(x => x !== s.id) }
}
async function reject(s, list) {
  if (isActing(s.id)) return
  acting.value = [...acting.value, s.id]
  try { await api.post(`/suggestions/${s.id}/reject`); dataChanged(); drop(s, list) }
  catch (e) { ui.error(e.message || 'Could not reject.') }
  finally { acting.value = acting.value.filter(x => x !== s.id) }
}
const pct = (c) => Math.round((c || 0) * 100)
onMounted(load)
</script>

<template>
  <div class="page">
    <h1>Review suggestions</h1>
    <MatchFoodsPrompt />

    <div v-if="loading" class="card"><p class="muted">Loading…</p></div>
    <div v-else-if="failed" class="card">
      <p class="muted">Couldn’t load suggestions. <a href="#" @click.prevent="load">Try again</a>.</p>
    </div>
    <div v-else-if="!categorize.length && !clusters.length" class="card empty">
      <div class="empty-ico">🗂️</div>
      <p>No category or family suggestions right now. Run <router-link to="/settings">Auto-categorize products</router-link> or
        <router-link to="/settings">Propose families</router-link> in Settings — confident categories
        apply automatically, and anything less certain shows up here.</p>
    </div>
    <template v-else>
      <div v-if="categorize.length" class="card">
        <h2 style="margin-top:0">Product categories ({{ categorize.length }})</h2>
        <div v-for="s in categorize" :key="s.id" class="review-row">
          <div class="rr-main">
            <strong>{{ s.product?.name || '—' }}</strong>
            <span class="muted" v-if="s.product"> ({{ s.product.category }})</span>
            <span style="opacity:.6"> → </span><span class="pill">{{ s.label }}</span>
            <span class="muted rr-meta"> · {{ pct(s.confidence) }}%<span v-if="s.rationale"> · {{ s.rationale }}</span></span>
          </div>
          <div class="rr-btns">
            <button class="secondary" :disabled="isActing(s.id)" @click="accept(s, categorize)">Accept</button>
            <button class="ghost" :disabled="isActing(s.id)" @click="reject(s, categorize)">Reject</button>
          </div>
        </div>
      </div>

      <div v-if="clusters.length" class="card">
        <h2 style="margin-top:0">Families ({{ clusters.length }})</h2>
        <div v-for="s in clusters" :key="s.id" class="review-row cluster">
          <div class="rr-head">
            <strong class="rr-main">{{ s.label }} <span class="muted" style="font-weight:400;font-size:.85rem">· {{ (s.members || []).length }} products</span></strong>
            <div class="rr-btns">
              <button class="secondary" :disabled="isActing(s.id)" @click="accept(s, clusters)">Accept &amp; group</button>
              <button class="ghost" :disabled="isActing(s.id)" @click="reject(s, clusters)">Reject</button>
            </div>
          </div>
          <div class="muted rr-members">{{ (s.members || []).map(m => m.name).join(', ') }}</div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.review-row {
  display:flex; justify-content:space-between; align-items:center; gap:12px;
  padding:10px 0; border-bottom:1px solid var(--border, #e5e7eb);
}
.review-row:last-child { border-bottom:0; }
.review-row.cluster { flex-direction:column; align-items:stretch; gap:4px; }
.rr-head { display:flex; justify-content:space-between; align-items:center; gap:12px; }
.rr-main { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.rr-members { font-size:.85rem; overflow:hidden; text-overflow:ellipsis;
  display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; }
.rr-btns { display:flex; gap:6px; flex-shrink:0; }
.pill {
  font-size:.8rem; padding:2px 8px; border-radius:999px;
  background:var(--surface-2, #f1f3f5); border:1px solid var(--border, #e5e7eb);
}
.ghost { background:none; border:1px solid transparent; color:var(--muted, #6b7280); }
.ghost:hover:not(:disabled) { color:var(--text, #111); border-color:var(--border, #e5e7eb); }
.empty { text-align:center; }
.empty-ico { font-size:2rem; }
@media (max-width:560px) {
  .review-row { flex-direction:column; align-items:stretch; }
  .rr-head { flex-direction:column; align-items:stretch; gap:6px; }
  .rr-btns { justify-content:flex-end; }
}
</style>

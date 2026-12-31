<script setup>
import { ref, onMounted, nextTick } from 'vue'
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

// Per-card DOM anchors: the list element and the heading (both cards' headings
// are programmatically focusable so focus always lands somewhere real).
const catUl = ref(null)
const catHead = ref(null)
const cluUl = ref(null)
const cluHead = ref(null)
const pageHead = ref(null)

// Accessible name for a row's action buttons: begins with the visible label text
// (WCAG 2.5.3 label-in-name) and names the row's subject. A categorize suggestion
// with no product (the API can return one) omits the product part — never 'undefined'.
function actionName(s, verb) {
  if (s.kind === 'cluster') return `${verb} suggestion for family "${s.label}" (${(s.members || []).length} items)`
  return s.product ? `${verb} suggestion for ${s.product.name}: ${s.label}` : `${verb} suggestion: ${s.label}`
}

function cardOf(kind) {
  return kind === 'cluster'
    ? { list: clusters, ul: cluUl, head: cluHead, otherList: categorize, otherUl: catUl }
    : { list: categorize, ul: catUl, head: catHead, otherList: clusters, otherUl: cluUl }
}

// Remove the row, then move focus to the next actionable row — the next row, or
// the previous one when the removed row was last. When this card just emptied
// (its heading unmounts with it), focus crosses to the other card's first row,
// or the page heading when the queue is now empty. Focus must never fall to
// <body>: the clicked button's DOM node is gone with the row.
async function drop(s) {
  const card = cardOf(s.kind)
  const ids = card.list.value.map(x => x.id)
  const i = ids.indexOf(s.id)
  const targetId = i < 0 ? null : (ids[i + 1] ?? ids[i - 1] ?? null)
  card.list.value = card.list.value.filter(x => x.id !== s.id)
  await nextTick()
  let el = null
  if (targetId != null && card.ul.value) {
    const li = Array.from(card.ul.value.children).find(n => n.dataset.id === String(targetId))
    el = li && li.querySelector('.rr-btns button')
  }
  if (!el && card.head.value) el = card.head.value
  if (!el && card.otherList.value.length && card.otherUl.value) {
    const li = card.otherUl.value.firstElementChild
    el = li && li.querySelector('.rr-btns button')
  }
  if (!el && pageHead.value) el = pageHead.value
  if (el) el.focus()
}

async function accept(s) {
  if (isActing(s.id)) return
  acting.value = [...acting.value, s.id]
  try { const r = await api.post(`/suggestions/${s.id}/accept`); dataChanged(); await drop(s); ui.success(`Applied “${r.label}”.`) }
  catch (e) { ui.error(e.message || 'Could not apply.') }
  finally { acting.value = acting.value.filter(x => x !== s.id) }
}
async function reject(s) {
  if (isActing(s.id)) return
  acting.value = [...acting.value, s.id]
  try { await api.post(`/suggestions/${s.id}/reject`); dataChanged(); await drop(s) }
  catch (e) { ui.error(e.message || 'Could not reject.') }
  finally { acting.value = acting.value.filter(x => x !== s.id) }
}
const pct = (c) => Math.round((c || 0) * 100)
onMounted(load)
</script>

<template>
  <div class="page">
    <h1 ref="pageHead" tabindex="-1">Review suggestions</h1>
    <MatchFoodsPrompt />

    <div v-if="loading" class="card"><p class="muted">Loading…</p></div>
    <div v-else-if="failed" class="card">
      <p class="muted">Couldn’t load suggestions. <a href="#" @click.prevent="load">Try again</a>.</p>
    </div>
    <div v-else-if="!categorize.length && !clusters.length" class="card empty">
      <div class="empty-ico" aria-hidden="true">🗂️</div>
      <p>No category or family suggestions right now. Run <router-link to="/settings">Auto-categorize products</router-link> or
        <router-link to="/settings">Propose families</router-link> in Settings — confident categories
        apply automatically, and anything less certain shows up here.</p>
    </div>
    <template v-else>
      <div v-if="categorize.length" class="card">
        <h2 ref="catHead" tabindex="-1" style="margin-top:0">Product categories ({{ categorize.length }})</h2>
        <ul ref="catUl" class="review-list" role="list">
          <li v-for="s in categorize" :key="s.id" class="review-row" :data-id="s.id">
            <div class="rr-main">
              <strong>{{ s.product?.name || '—' }}</strong>
              <span class="muted" v-if="s.product"> ({{ s.product.category }})</span>
              <span style="opacity:.6" aria-hidden="true"> → </span><span class="pill">{{ s.label }}</span>
              <span class="muted rr-meta"> · {{ pct(s.confidence) }}%<span v-if="s.rationale"> · {{ s.rationale }}</span></span>
            </div>
            <div class="rr-btns">
              <button class="secondary" :disabled="isActing(s.id)" :aria-label="actionName(s, 'Accept')" @click="accept(s)">Accept</button>
              <button class="ghost" :disabled="isActing(s.id)" :aria-label="actionName(s, 'Reject')" @click="reject(s)">Reject</button>
            </div>
          </li>
        </ul>
      </div>

      <div v-if="clusters.length" class="card">
        <h2 ref="cluHead" tabindex="-1" style="margin-top:0">Families ({{ clusters.length }})</h2>
        <ul ref="cluUl" class="review-list" role="list">
          <li v-for="s in clusters" :key="s.id" class="review-row cluster" :data-id="s.id">
            <div class="rr-head">
              <strong class="rr-main">{{ s.label }} <span class="muted" style="font-weight:400;font-size:.85rem">· {{ (s.members || []).length }} products</span></strong>
              <div class="rr-btns">
                <button class="secondary" :disabled="isActing(s.id)" :aria-label="actionName(s, 'Accept & group')" @click="accept(s)">Accept &amp; group</button>
                <button class="ghost" :disabled="isActing(s.id)" :aria-label="actionName(s, 'Reject')" @click="reject(s)">Reject</button>
              </div>
            </div>
            <div class="muted rr-members">{{ (s.members || []).map(m => m.name).join(', ') }}</div>
          </li>
        </ul>
      </div>
    </template>
  </div>
</template>

<style scoped>
.review-list { list-style:none; margin:0; padding:0; }
h1:focus, h2:focus { outline:none; }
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
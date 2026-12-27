<script setup>
import { ref, onMounted } from 'vue'
import { api, apiUrl, getToken } from '../api'

// ── Database backend + migrate SQLite → an empty PostgreSQL ───────────────────
const dbBackend = ref('sqlite')
// Owner-only DB-target facts (backend + host/db, credentials stripped server-side)
// for the "run all three apps on one database" helper below. Never carries a password.
const dbTarget = ref(null)
const pgUrl = ref('')
const pgBusy = ref(false)
const pgResult = ref(null)   // { total, tables, next }
const pgMsg = ref('')
async function loadDbBackend() {
  try { dbBackend.value = (await api.get('/meta')).dbBackend || 'sqlite' } catch (e) { /* leave default */ }
  try { dbTarget.value = await api.get('/db-target') } catch (e) { /* helper card degrades to backend only */ }
}
async function migratePg() {
  if (!pgUrl.value.trim()) return
  if (!confirm('Copy all data into this PostgreSQL database? It must be empty. Your current SQLite data is left untouched.')) return
  pgBusy.value = true; pgMsg.value = ''; pgResult.value = null
  try {
    pgResult.value = await api.post('/migrate/postgres', { targetUrl: pgUrl.value.trim() })
    pgMsg.value = ''
  } catch (e) { pgMsg.value = '⚠️ ' + (e.message || 'Migration failed.') } finally { pgBusy.value = false }
}

// ── Export / import a portable snapshot ──────────────────────────────────────
const importing = ref(false)
const skipped = ref([])       // [{ kind, name, reason }]: what the import left out
const KINDS = { location: 'Location', ownFood: 'Food you added', itemWeight: 'Weight for one', packWeight: 'Pack weight',
  product: 'Product', stock: 'Stock', shopping: 'Shopping item' }
const result = ref('')
function triggerBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a'); a.href = url; a.download = filename; a.click()
  URL.revokeObjectURL(url)
}
async function exportJson() {
  triggerBlob(new Blob([JSON.stringify(await api.get('/export'), null, 2)], { type: 'application/json' }), 'edibl-export.json')
}
async function exportCsv() {
  const res = await fetch(apiUrl('/export/stock.csv'), { headers: getToken() ? { Authorization: getToken() } : {} })
  triggerBlob(await res.blob(), 'edibl-stock.csv')
}
async function backupDb() {
  const res = await fetch(apiUrl('/export/backup.db'), { headers: getToken() ? { Authorization: getToken() } : {} })
  if (!res.ok) return
  const stamp = new Date().toISOString().slice(0, 10)
  triggerBlob(await res.blob(), `edibl-backup-${stamp}.db`)
}
async function importFile(e) {
  const file = e.target.files?.[0]; e.target.value = ''
  if (!file) return
  importing.value = true; result.value = ''; skipped.value = []
  try {
    const said = await api.post('/import', JSON.parse(await file.text())), c = said.imported
    skipped.value = said.skipped || []
    result.value = `✓ Imported ${c.products} products, ${c.locations} locations, ${c.stock} stock lots, ${c.shopping} shopping items.`
  } catch (err) { result.value = '⚠️ Import failed: ' + (err.message || 'invalid file') } finally { importing.value = false }
}

onMounted(loadDbBackend)
</script>

<template>
  <div class="page-head"><h1>🗄️ Database</h1></div>

  <div class="card" v-if="dbBackend === 'sqlite'">
    <h2>🐘 Migrate to PostgreSQL</h2>
    <p class="muted" style="margin-top:0">Edibl runs on its built-in <strong>SQLite</strong> database (recommended for most).
      To move to an external <strong>PostgreSQL</strong>, enter an <strong>empty</strong> Postgres database below and click Migrate —
      Edibl copies everything across, leaving your SQLite data untouched. Then set the add-on's
      <code>database_url</code> (or <code>EDIBL_DATABASE_URL</code>) to the same URL and restart to run on Postgres.</p>
    <label class="field"><span>Target PostgreSQL URL</span>
      <input v-model="pgUrl" placeholder="postgresql+psycopg://user:pass@host:5432/dbname" /></label>
    <div class="row" style="justify-content:flex-end">
      <button :disabled="pgBusy || !pgUrl.trim()" @click="migratePg">{{ pgBusy ? 'Migrating…' : 'Migrate data' }}</button></div>
    <div v-if="pgResult" style="border:1px solid var(--primary,#2f9e57);border-radius:8px;padding:10px 12px;margin-top:10px;background:rgba(47,158,87,.10)">
      <p style="margin:0 0 4px"><strong>✓ Copied {{ pgResult.total }} rows.</strong></p>
      <p class="muted" style="margin:0;font-size:.85rem">{{ pgResult.next }}</p>
    </div>
    <p v-if="pgMsg" class="muted" style="font-size:.85rem;margin-top:8px">{{ pgMsg }}</p>
  </div>
  <div class="card" v-else>
    <h2>🐘 PostgreSQL</h2>
    <p class="muted" style="margin:0">Edibl is running on an external PostgreSQL database.</p>
  </div>

  <div class="card">
    <h2>🔗 Run all three apps on one database</h2>
    <p class="muted" style="margin-top:0">Edibl, HomeHoard and myMeal can share a single PostgreSQL
      <strong>server</strong> — each app keeps its own database on it. Point every add-on at the same
      server, then restart. Set each app's URL to its own database name:</p>
    <div class="envlist">
      <div><code>EDIBL_DATABASE_URL</code><span class="muted">Edibl</span></div>
      <div><code>HBOX_DATABASE_URL</code><span class="muted">HomeHoard</span></div>
      <div><code>MYMEAL_DATABASE_URL</code><span class="muted">myMeal</span></div>
    </div>
    <div v-if="dbTarget && dbTarget.backend === 'postgresql'" class="target">
      <span class="muted">This Edibl is on</span>
      <strong>PostgreSQL</strong>
      <span v-if="dbTarget.host" class="muted">at</span>
      <strong v-if="dbTarget.host">{{ dbTarget.host }}<span v-if="dbTarget.port">:{{ dbTarget.port }}</span></strong>
      <span v-if="dbTarget.database" class="muted">·</span>
      <strong v-if="dbTarget.database">{{ dbTarget.database }}</strong>
    </div>
    <p v-else class="muted target" style="margin:0">This Edibl is on its built-in <strong>SQLite</strong> database. Migrate to PostgreSQL above first, then point the other apps at that same server.</p>
    <p class="muted" style="font-size:.8rem;margin-top:8px">The database password is never shown here — set it in each add-on's own config.</p>
  </div>

  <div class="card">
    <h2>Export</h2>
    <p class="muted" style="margin-top:0">Download a portable snapshot of your inventory — to keep, or to move to another Edibl instance. (Home Assistant already backs up the add-on's storage automatically.) Your answers to “Does this count as milk?” are not in it: Edibl asks again after an import.</p>
    <div class="row wrap">
      <button @click="exportJson">⬇️ Export JSON (full)</button>
      <button class="secondary" @click="exportCsv">⬇️ Stock as CSV</button>
      <button class="secondary" @click="backupDb" title="A consistent copy of the whole database file">💾 Backup database</button>
    </div>
  </div>

  <div class="card">
    <h2>Import</h2>
    <p class="muted" style="margin-top:0">Restore from an exported JSON file. Import is <strong>additive</strong> — it creates products, locations, stock, and shopping items that don't already exist, and never deletes anything.</p>
    <label class="secondary" style="cursor:pointer;display:inline-block;padding:9px 15px;border-radius:var(--radius-sm);border:1px solid var(--border);background:var(--surface);font-weight:600;font-size:.9rem">
      {{ importing ? 'Importing…' : '⬆️ Choose export file' }}
      <input type="file" hidden accept=".json,application/json" :disabled="importing" @change="importFile" />
    </label>
    <p v-if="result" style="margin-top:10px" role="status">{{ result }}</p>
    <div v-if="skipped.length" class="skipped">
      <p><strong>{{ skipped.length === 1 ? 'One thing was' : `${skipped.length} things were` }} left out.</strong>
        {{ skipped.length === 1 ? 'It' : 'They' }} could not be read from the file, so check and add {{ skipped.length === 1 ? 'it' : 'them' }} by hand.</p>
      <ul>
        <li v-for="(s, n) in skipped.slice(0, 50)" :key="n"><strong>{{ KINDS[s.kind] || 'Entry' }}{{ s.name ? ` “${s.name}”` : '' }}:</strong> {{ s.reason }}</li>
      </ul>
      <p v-if="skipped.length > 50">And {{ skipped.length - 50 }} more.</p>
    </div>
  </div>
</template>

<style scoped>
.card .field input:not([type="checkbox"]):not([type="file"]),
.card .field select { max-width: 520px; }
.card label.field > span { color: var(--text); font-size: .84rem; }
.envlist { display: flex; flex-direction: column; gap: 6px; margin: 10px 0 4px; }
.envlist > div { display: flex; align-items: baseline; gap: 10px; }
.envlist code { font-size: .82rem; }
.envlist .muted { font-size: .8rem; }
.skipped { margin-top: 12px; padding: 12px; border: 1px solid var(--border); border-radius: var(--radius-sm); font-size: .9rem; overflow-wrap: anywhere; }
.skipped p { margin: 0; }
.skipped ul { margin: 8px 0; padding-left: 20px; }
.target { margin-top: 10px; padding: 8px 12px; border: 1px solid var(--border);
  border-radius: var(--radius-sm); background: var(--surface); display: flex;
  flex-wrap: wrap; gap: 6px; align-items: baseline; font-size: .88rem; }
</style>

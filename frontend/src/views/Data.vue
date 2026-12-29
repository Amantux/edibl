<script setup>
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { api } from '../api'
import { useJobRunner } from '../composables/useJobRunner'
import { dataChanged, useLiveRefresh } from '../live'
import { ui } from '../ui'
import { importBodies, keyNote, olderUrl, probeBody, saveBody, showConnection } from '../utils/aiConnection'
import { verdictMessage } from '../utils/testVerdict'
import AiKeyNote from '../components/AiKeyNote.vue'
import ModelNotice, { sameServer } from '../components/ModelNotice.vue'
import InsecureLanNotice from '../components/InsecureLanNotice.vue'

const s = ref(null)                       // /assistant/settings view
const form = ref({ provider: '', baseUrl: '', model: '', apiKey: '', agentId: '' })
const saving = ref(false)
const saved = ref('')
const models = ref([])
const modelsMsg = ref('')
const loadingModels = ref(false)

// Household default for streaming chat replies (owner-editable; each browser
// overrides it on the chat widget). Default is classic POST.
const chatStreamDefault = ref(false)
const chatSaving = ref(false)
async function loadChatDefault() {
  try { chatStreamDefault.value = !!(await api.get('/assistant/config')).stream } catch (e) { /* keep default */ }
}
async function saveChatDefault(on) {
  chatSaving.value = true
  try {
    chatStreamDefault.value = !!(await api.put('/assistant/chat-settings', { stream: on })).stream
    ui.success('Saved chat default')
  } catch (e) { ui.error(e.message || 'Could not save') } finally { chatSaving.value = false }
}
onMounted(loadChatDefault)

// Async-job AI preference: a provider+model default for background jobs, separate
// from chat. Blank provider = same as chat. A per-run choice still wins.
const blankJobArea = () => ({ provider: '', model: '', baseUrl: '', apiKey: '', apiKeySet: false })
const jobAi = ref({ enrich: blankJobArea(), organize: blankJobArea() })
const jobAiSaving = ref(false)
const JOB_AREAS = [
  { k: 'enrich', l: 'Enrichment (product descriptions)' },
  { k: 'organize', l: 'Background (auto-categorize + families)' },
]
const jobSaved = ref({})                  // the last answer, to tell what was edited
const jobConn = (area) => jobSaved.value.connections?.[area]?.[jobAi.value[area].provider]
// Daily AI chores (owner toggle, same job-settings PUT): the worker enqueues at
// most one chore job per household per day — categorize + describe, unattended,
// honoring the daily AI budget. lastRun is read-only (null = never).
const autoChore = ref({ enabled: false, lastRun: null })
const choreSaving = ref(false)
function setAutoChore(v) {
  autoChore.value = { enabled: !!v.autoChore?.enabled,
                      lastRun: v.autoChore?.lastRun ?? null }
}
async function saveAutoChore(on) {
  choreSaving.value = true
  try {
    setAutoChore(await api.put('/assistant/job-settings', { autoChore: { enabled: on } }))
    ui.success(on ? 'Daily AI chores on' : 'Daily AI chores off')
  } catch (e) { ui.error(e.message || 'Could not save') } finally { choreSaving.value = false }
}
function setJobAi(v) {
  jobSaved.value = v
  jobAi.value = Object.fromEntries(['enrich', 'organize'].map((a) =>
    [a, { ...blankJobArea(), ...v[a] }]))
  setAutoChore(v)
}
async function loadJobAi() {
  try { setJobAi(await api.get('/assistant/job-settings')) } catch (e) { /* keep defaults */ }
}
function jobProviderChanged(area) {
  showConnection(jobAi.value[area], jobSaved.value.connections?.[area])
  jobModels.value[area] = []
}
// Saves both areas, or with `confirmArea` accepts that area's older key.
async function saveJobAi(confirmArea) {
  jobAiSaving.value = true
  try {
    const body = {}
    for (const a of confirmArea ? [confirmArea] : ['enrich', 'organize']) {
      body[a] = saveBody(jobAi.value[a], jobSaved.value[a], jobConn(a),
        confirmArea ? { confirmKey: true } : {})
    }
    const v = await api.put('/assistant/job-settings', body)
    const other = confirmArea === 'enrich' ? 'organize' : 'enrich'
    const unsaved = jobAi.value[other]
    setJobAi(v)
    if (confirmArea) jobAi.value[other] = unsaved
    ui.success('Saved background-task AI')
  } catch (e) { ui.error(e.message || 'Could not save') } finally { jobAiSaving.value = false }
}

function clearJobKey(area) {
  jobAi.value[area].apiKey = ''
  jobAi.value[area].clearApiKey = true
  jobAi.value[area].apiKeySet = false
}
onMounted(loadJobAi)

// ── Cross-app AI settings sync (a copyable, secret-free string) ──────────────
// Edibl / HomeHoard / myMeal ship together; this lets you configure the AI once
// and paste the same provider / model / streaming / background-job choices into
// the others. The API key is NEVER included in the string and NEVER sent on
// apply — each app keeps its own key. Field names are app-agnostic so the same
// string pastes into the other two apps' Settings.
const syncPaste = ref('')
const syncMsg = ref('')
const syncApplying = ref(false)
// Opt-in: include the provider API key in the copied string. Its own field —
// the main provider form's apiKey is write-only and cleared after save.
const syncIncludeKey = ref(false)
const syncKey = ref('')

function b64encode(str) {
  const bytes = new TextEncoder().encode(str)
  let bin = ''
  for (const b of bytes) bin += String.fromCharCode(b)
  return btoa(bin)
}
function b64decode(b64) {
  const bin = atob(b64)
  return new TextDecoder().decode(Uint8Array.from(bin, (c) => c.charCodeAt(0)))
}

function copyAiSettings() {
  const cfg = {
    v: 1,
    provider: form.value.provider || '',
    baseUrl: form.value.baseUrl || '',
    model: form.value.model || '',
    stream: !!chatStreamDefault.value,
    jobEnrich: { provider: jobAi.value.enrich?.provider || '', model: jobAi.value.enrich?.model || '' },
    jobOrganize: { provider: jobAi.value.organize?.provider || '', model: jobAi.value.organize?.model || '' },
  }
  // Only carry the key when the operator opts in AND typed one — and only then
  // bump to the AICFG2 marker so a keyless copy is byte-for-byte the old AICFG1.
  const withKey = syncIncludeKey.value && !!syncKey.value.trim()
  if (withKey) cfg.apiKey = syncKey.value.trim()
  const str = (withKey ? 'AICFG2:' : 'AICFG1:') + b64encode(JSON.stringify(cfg))
  const done = () => { syncKey.value = ''; syncIncludeKey.value = false }
  try {
    navigator.clipboard.writeText(str)
    ui.success(withKey
      ? 'Copied, including your API key — paste into your other apps’ Settings, then clear your clipboard.'
      : 'Copied — paste into your other apps’ Settings. Your API key is not included.')
    done()
  } catch (e) {
    // Clipboard unavailable (e.g. insecure context) — surface it to copy by hand.
    syncPaste.value = str
    ui.info('Copy the string in the box below into your other apps’ Settings.')
    done()
  }
}

async function applyAiSettings() {
  const raw = (syncPaste.value || '').trim()
  syncMsg.value = ''
  const prefix = ['AICFG1:', 'AICFG2:'].find((p) => raw.startsWith(p))
  if (!prefix) {
    syncMsg.value = '⚠️ That doesn’t look like an AI settings string (it should start with “AICFG1:”).'
    return
  }
  // Parsed in one expression so there is no dead initial assignment: the old
  // `let cfg = null` was always overwritten by the try/catch below, which
  // eslint 10's no-useless-assignment (new in its recommended set) flags.
  const cfg = (() => {
    try { return JSON.parse(b64decode(raw.slice(prefix.length))) } catch { return null }
  })()
  if (!cfg || typeof cfg !== 'object') {
    syncMsg.value = '⚠️ Couldn’t read that settings string — it may be incomplete or copied wrong.'
    return
  }
  syncApplying.value = true
  try {
    // The key goes along only when the string included one (AICFG2).
    const { chat, jobs } = importBodies(cfg)
    await api.put('/assistant/settings', chat)
    await api.put('/assistant/chat-settings', { stream: !!cfg.stream })
    await api.put('/assistant/job-settings', jobs)
    await Promise.all([loadSettings(), loadChatDefault(), loadJobAi()])
    const hadKey = typeof cfg.apiKey === 'string' && !!cfg.apiKey
    syncPaste.value = ''  // don't leave the secret in the DOM
    ui.success(hadKey
      ? 'AI settings and API key applied.'
      : 'AI settings applied. Add this provider’s API key above if it needs one.')
  } catch (e) {
    syncMsg.value = '⚠️ ' + (e.message || 'Could not apply settings.')
  } finally {
    syncApplying.value = false
  }
}

// Model picker for the background-task preference: probe the chosen provider
// (blank = the chat provider) for its models, so you can pick a small/local SLM
// instead of typing it. Asks the server and key shown for the area.
const jobModels = ref({ enrich: [], organize: [] })
const jobModelsLoading = ref({ enrich: false, organize: false })
async function listJobModels(area) {
  jobModelsLoading.value[area] = true
  try {
    const r = await api.post('/assistant/models', probeBody(jobAi.value[area], jobConn(area), area))
    jobModels.value[area] = r.models || []
    if (r.error) ui.error('Could not list models: ' + r.error)
    else if (!jobModels.value[area].length) ui.info('No models found — type the model name')
  } catch (e) { ui.error(e.message || 'Could not list models') } finally { jobModelsLoading.value[area] = false }
}

const providerLabels = { '': '— none (disabled) —', ollama: 'Ollama',
  openai: 'OpenAI-compatible', anthropic: 'Anthropic',
  homeassistant: "Home Assistant's agent" }

// --- myMeal connection ---
const mm = ref(null)
const mmForm = ref({ url: '', token: '' })
const mmMsg = ref('')
const mmBusy = ref(false)
async function loadMyMeal() {
  try {
    mm.value = await api.get('/integrations/mymeal')
    mmForm.value = { url: mm.value.url || '', token: '' }
  } catch (e) { mm.value = { source: 'none' } }
}
function _testMsg(r) {
  return !r.configured ? '⚠️ No myMeal URL set — paste a connect link, pick a discovered add-on, or enter the URL below.'
    : r.reachable ? `✓ Connected — myMeal has ${r.items} planned ingredient(s).`
      : '⚠️ Saved, but can’t reach it: ' + (r.error || 'no response')
        + '. Check the URL/token, or that myMeal is running.'
}
async function saveMyMeal() {
  mmBusy.value = true; mmMsg.value = 'Saving…'
  try {
    const body = { url: mmForm.value.url }
    if (mmForm.value.token) body.token = mmForm.value.token
    mm.value = await api.put('/integrations/mymeal', body)
    mmForm.value = { url: mm.value.url || '', token: '' }
    mmMsg.value = 'Saved — testing…'
    mmMsg.value = _testMsg(await api.post('/integrations/mymeal/test'))
  } catch (e) { mmMsg.value = '⚠️ ' + (e.message || 'save failed') } finally { mmBusy.value = false }
}
async function testMyMeal() {
  mmBusy.value = true; mmMsg.value = 'Testing…'
  try {
    mmMsg.value = _testMsg(await api.post('/integrations/mymeal/test'))
  } catch (e) { mmMsg.value = '⚠️ ' + (e.message || 'error') } finally { mmBusy.value = false }
}
async function pullMyMeal() {
  mmBusy.value = true; mmMsg.value = 'Pulling…'
  try {
    const r = await api.post('/integrations/mymeal/pull')
    mmMsg.value = `✓ Pulled ${r.pulled} planned item(s) from myMeal.`
  } catch (e) { mmMsg.value = '⚠️ ' + (e.message || 'pull failed') } finally { mmBusy.value = false }
}
const mmCandidates = ref([])
async function discoverMyMeal() {
  mmBusy.value = true; mmMsg.value = 'Searching Home Assistant…'; mmCandidates.value = []
  try {
    const r = await api.post('/integrations/mymeal/discover')
    mmCandidates.value = r.candidates || []
    if (!r.available) mmMsg.value = 'Add-on discovery only works when Edibl runs as a Home Assistant add-on.'
    else if (!mmCandidates.value.length) mmMsg.value = 'No myMeal add-on found — enter the URL manually.'
    else mmMsg.value = `Found ${mmCandidates.value.length} add-on(s) — pick one below.`
  } catch (e) { mmMsg.value = '⚠️ ' + (e.message || 'error') } finally { mmBusy.value = false }
}
async function useCandidate(cnd) {
  mmForm.value.url = cnd.url
  mmMsg.value = `Connecting “${cnd.name}”…`
  await saveMyMeal()
}
function decodeConnect(str, expectApp) {
  const m = /^([a-z]+)-connect:(.+)$/.exec((str || '').trim())
  if (!m) return null
  try {
    const obj = JSON.parse(decodeURIComponent(escape(atob(m[2]))))
    return (!expectApp || obj.app === expectApp) ? obj : null
  } catch (e) { return null }
}
async function pasteMymealConnect(str) {
  const obj = decodeConnect(str, 'mymeal')
  if (!obj) { mmMsg.value = '⚠️ That doesn’t look like a myMeal connect link.'; return }
  mmForm.value.url = obj.url || mmForm.value.url
  mmForm.value.token = obj.token || ''
  mmMsg.value = 'Connecting from the link…'
  await saveMyMeal()
}
const mmDiag = ref('')
async function diagnoseMyMeal() {
  mmBusy.value = true; mmDiag.value = ''
  try {
    mmDiag.value = JSON.stringify(await api.get('/integrations/mymeal/discover/debug'), null, 2)
  } catch (e) { mmDiag.value = 'Error: ' + (e.message || 'failed') } finally { mmBusy.value = false }
}

// AI descriptions: an async background job (survives navigation) that looks
// products up online (Ollama web search) and stores searchable text.
const enrichJob = ref(null)
const enrichStarting = ref(false)
let enrichTimer = null
let enrichPollFails = 0
const enrichActive = computed(() =>
  enrichJob.value && ['pending', 'running'].includes(enrichJob.value.status))

async function describeProducts() {
  if (enrichStarting.value) return
  enrichStarting.value = true
  try {
    enrichJob.value = await api.post('/jobs/enrich')
    pollEnrich()
  } catch (e) { ui.error(e.message || 'Could not start enrichment.') }
  finally { enrichStarting.value = false }
}
async function pollEnrich() {
  if (!enrichJob.value) return
  const id = enrichJob.value.id
  try {
    enrichJob.value = await api.get(`/jobs/${id}`)
    enrichPollFails = 0
    if (enrichJob.value.status === 'done') {
      // Terminal state observed: bump dataVersion so live views (activity
      // feed, Review badge) refetch without a manual reload.
      dataChanged()
      const r = enrichJob.value.result || {}
      ui.success(`Described ${r.described ?? 0} product(s).` +
        (r.remaining ? ` ${r.remaining} still missing — run again to continue.` : ''))
      return
    }
    if (enrichJob.value.status === 'error') {
      dataChanged()
      ui.error(enrichJob.value.error || 'Enrichment failed.')
      return
    }
  } catch (e) {
    // Gave up after 5 consecutive failures — same rationale as useJobRunner:
    // the job may still have finished server-side, so refetch the live views.
    if (++enrichPollFails >= 5) { enrichJob.value = null; dataChanged(); ui.error('Lost track of the job.'); return }
  }
  enrichTimer = setTimeout(pollEnrich, 1500)
}
async function resumeEnrich() {
  try {
    const r = await api.get('/jobs?kind=enrich')
    const active = (r.items || []).find(j => ['pending', 'running'].includes(j.status))
    if (active) { enrichJob.value = active; pollEnrich() }
  } catch (e) { /* optional */ }
}
onUnmounted(() => clearTimeout(enrichTimer))

// AI organize: auto-categorize products + propose family groupings (jobs).
const {
  job: catJob, starting: catStarting, active: catActive,
  start: startCategorize, resume: resumeCategorize, stop: stopCategorize,
} = useJobRunner('categorize', {
  onDone: (j) => j.status === 'error'
    ? ui.error(j.error || 'Categorize failed.')
    : ui.success(`Categorize: ${j.result?.applied ?? 0} applied, ${j.result?.queued ?? 0} to review.`),
})
const {
  starting: cluStarting, active: cluActive,
  start: startCluster, resume: resumeCluster, stop: stopCluster,
} = useJobRunner('cluster', {
  onDone: (j) => j.status === 'error'
    ? ui.error(j.error || 'Grouping failed.')
    : ui.success(`Found ${j.result?.proposed ?? 0} grouping(s) to review.`),
})
const organizeForm = ref({ note: '', model: '' })
function organizeBody() {
  const b = {}
  if (organizeForm.value.note.trim()) b.note = organizeForm.value.note.trim()
  if (organizeForm.value.model.trim()) b.model = organizeForm.value.model.trim()
  return b
}
// Update existing data: reprocess items added before the ingestion fixes
// (re-classify stuck "other" items, assign families, recompute estimated expiries).
const {
  job: reproJob, active: reproActive,
  start: startReprocess, resume: resumeReprocess, stop: stopReprocess,
} = useJobRunner('reprocess', {
  onDone: (j) => j.status === 'error'
    ? ui.error(j.error || 'Update failed.')
    : ui.success(`Updated existing data — ${j.result?.reclassified ?? 0} re-categorized · `
        + `${j.result?.familyAssigned ?? 0} grouped · ${j.result?.expiryUpdated ?? 0} expiries fixed`),
})
onMounted(() => { resumeCategorize(); resumeCluster(); resumeReprocess() })
onUnmounted(() => { stopCategorize(); stopCluster(); stopReprocess() })

// ── Recent activity feed ─────────────────────────────────────────────────────
// A read-only render of GET /jobs (newest first, backend-ordered): kind, status,
// the backend's one-line summary, and a relative time. Pure render of existing
// data — one list fetch, kept current by the live triggers (focus, visibility,
// dataChanged when a job finishes, 30s poll). Reloads are SILENT per live.js's
// contract: the list swaps in place, no spinner; a failed refetch keeps the
// previous list and surfaces a thin error note instead.
const activity = ref(null)            // null until the first load lands
const activityErr = ref('')
// Status words for the pill, and the summary's last-resort fallback.
const ACTIVITY_STATUS = { pending: 'Pending', running: 'Running', done: 'Done', error: 'Failed' }
async function loadActivity() {
  try {
    const r = await api.get('/jobs?limit=10')
    activity.value = r.items || []
    activityErr.value = ''
  } catch (e) { activityErr.value = e.message || 'Could not load recent activity' }
}
// Relative time, local to this view (its single consumer): coarse buckets, then
// a short locale date. A missing/invalid timestamp renders nothing.
function ago(iso) {
  if (!iso) return ''
  // Job timestamps serialize as naive UTC wall-clock (SQLite's DateTime strips
  // the offset), and JS parses marker-less date-times as LOCAL time — tag them
  // UTC or every row is off by the browser's offset. A string that already
  // carries Z/±hh:mm parses as-is.
  const tagged = /(?:Z|[+-]\d{2}:?\d{2})$/.test(iso)
  const t = new Date(tagged ? iso : iso + 'Z').getTime()
  if (!Number.isFinite(t)) return ''
  const s = Math.max(0, (Date.now() - t) / 1000)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  if (s < 604800) return `${Math.floor(s / 86400)}d ago`
  return new Date(t).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}
onMounted(loadActivity)
useLiveRefresh(loadActivity)

onMounted(() => { loadSettings(); loadMyMeal(); resumeEnrich() })
async function loadSettings() {
  try {
    s.value = await api.get('/assistant/settings')
    setForm(s.value)
    // Ledger retention (the usage panel's field, declared with that block
    // below). The stored 0 means keep forever and renders as the input's
    // blank state — never as "0 days", which would read as "delete all".
    keepDays.value = s.value.aiUsageKeepDays > 0 ? String(s.value.aiUsageKeepDays) : ''
    if (canList.value) loadModels()
  } catch (e) { s.value = { providers: [''], defaults: {}, needsKey: {}, canListModels: {} }; keepDays.value = '' }
}
function setForm(v) {
  form.value = { provider: v.provider, baseUrl: v.baseUrl, model: v.model, apiKey: '', agentId: v.agentId || '' }
}
const def = computed(() => (s.value?.defaults || {})[form.value.provider] || {})
const conn = computed(() => s.value?.connections?.[form.value.provider])
const chatKeyNote = computed(() => keyNote(form.value, conn.value, providerLabels[form.value.provider]))
// Owner-level plain-HTTP LAN opt-in, read-only here (env/add-on option). False
// when the field is absent (older backend, or a failed settings load).
const allowInsecureLan = computed(() => !!s.value?.allowInsecureLan)
const needsKey = computed(() => (s.value?.needsKey || {})[form.value.provider])
const showKey = computed(() => ['ollama', 'openai', 'anthropic'].includes(form.value.provider))
const canList = computed(() => (s.value?.canListModels || {})[form.value.provider])

watch(() => form.value.provider, () => {
  models.value = []; modelsMsg.value = ''; testMsg.value = ''
  // Before loadModels, which sends the saved key to the URL in the form.
  showConnection(form.value, s.value?.connections)
  if (canList.value) loadModels()
})

async function loadModels() {
  if (!canList.value) return
  loadingModels.value = true; modelsMsg.value = ''
  try {
    const r = await api.post('/assistant/models', probeBody(form.value, conn.value))
    models.value = r.models || []
    if (r.error) modelsMsg.value = 'Could not list models: ' + r.error
    else if (!models.value.length) modelsMsg.value = 'No models found on this server.'
    else modelsMsg.value = `${models.value.length} models available`
  } catch (e) { modelsMsg.value = e.message || 'Could not reach the server.' } finally { loadingModels.value = false }
}

async function save(extra = {}) {
  saving.value = true; saved.value = ''
  try {
    const body = saveBody(form.value, s.value, conn.value, extra)
    s.value = await api.put('/assistant/settings', body)
    setForm(s.value)
    saved.value = '✓ Saved — the chat assistant will use this.'
  } catch (e) { saved.value = '⚠️ ' + (e.message || 'save failed') } finally { saving.value = false }
}

// Test connection: verify the form's CURRENT values against the provider BEFORE
// saving — a blank key field means "the saved key", exactly like Load models, so
// the verdict probes what the model picker / chat would actually reach. The
// verdict is inline state (green/red); ui.* carries the transient toast. The
// api_key goes out in the request body only — it is never rendered or logged.
const testing = ref(false)
const testMsg = ref('')
const testOk = ref(false)
async function testConnection() {
  testing.value = true; testOk.value = false; testMsg.value = 'Testing…'
  try {
    const m = verdictMessage(await api.post('/assistant/test', probeBody(form.value, conn.value)))
    testOk.value = m.ok
    testMsg.value = m.text
    if (m.ok) ui.success(m.text); else ui.error(m.text)
  } catch (e) {
    testMsg.value = '⚠️ ' + (e.message || 'test failed')
    ui.error(testMsg.value)
  } finally { testing.value = false }
}

async function resetSettings() {
  saving.value = true; saved.value = ''
  try {
    s.value = await api.del('/assistant/settings')
    setForm(s.value)
    saved.value = '↩ Reset — now using the add-on / env config.'
  } catch (e) { saved.value = '⚠️ ' + (e.message || 'reset failed') } finally { saving.value = false }
}

// ── AI usage: token ledger, daily budget, price table ───────────────────────
// Every AI call meters its tokens into the household ledger; this panel shows
// the totals (derived client-side from the endpoint's per-day array — today /
// 7d / 30d), lets the owner set a daily token budget (background AI jobs pause
// once it is reached; chat is never blocked) and per-provider prices ($/1M
// tokens) that turn tokens into an estimated cost. An unknown provider or a
// missing rate leaves the cost null — tokens only, never a fabricated $0.
const PRICE_PROVIDERS = ['ollama', 'openai', 'anthropic', 'homeassistant']
const blankPriceRows = () => Object.fromEntries(PRICE_PROVIDERS.map((p) => [p, { in: '', out: '' }]))
const PURPOSE_LABELS = {
  chat: 'Chat', 'chat-stream': 'Chat (streamed)',
  extract: 'Receipt extraction (text)', 'vision-extract': 'Receipt extraction (photo)',
  classify: 'Food classification', categorize: 'Auto-categorize',
  cluster: 'Family grouping', disambiguate: 'Disambiguation',
  enrich: 'Product descriptions', placement: 'Item placement',
  'describe-area': 'Area descriptions', 'unit-reconcile': 'Unit sync',
  reprocess: 'Reprocess data', chore: 'Daily chores',
}
const usage = ref(null)            // GET /assistant/usage?days=30
const usageErr = ref('')
const usageBudget = ref('')        // input string; blank = no budget
const usagePrices = ref(blankPriceRows())
const usageSaving = ref(false)
const usageMsg = ref('')

async function loadUsage() {
  usageErr.value = ''
  try {
    usage.value = await api.get('/assistant/usage?days=30')
    usageBudget.value = usage.value.budgetTokens != null ? String(usage.value.budgetTokens) : ''
    const saved = usage.value.prices || {}
    // The fixed provider rows plus anything already stored under another key,
    // so saving can never silently drop a price this UI does not render.
    const keys = [...new Set([...PRICE_PROVIDERS, ...Object.keys(saved)])]
    usagePrices.value = Object.fromEntries(keys.map((p) => {
      const e = saved[p] || {}
      return [p, { in: e.in != null ? String(e.in) : '', out: e.out != null ? String(e.out) : '' }]
    }))
  } catch (e) { usageErr.value = e.message || 'Could not load AI usage' }
}
onMounted(loadUsage)

// One window's figures summed from the per-day array (newest first). The cost
// is the sum of the PRICED days and null when nothing is priced — the same
// rule the backend applies per day/purpose, so an unpriced setup sees tokens.
function _sumWindow(list) {
  let tokens = 0, calls = 0, cost = null
  for (const d of list) {
    tokens += d.tokens || 0
    calls += d.calls || 0
    if (d.costUsd != null) cost = (cost || 0) + d.costUsd
  }
  return { tokens, calls, cost }
}
const usageSummary = computed(() => {
  const days = usage.value?.days || []
  return [
    { name: 'today', ..._sumWindow(days.slice(0, 1)) },
    { name: 'last 7 days', ..._sumWindow(days.slice(0, 7)) },
    { name: 'last 30 days', ..._sumWindow(days.slice(0, 30)) },
  ]
})
// The 30-day window rolled up per purpose, busiest first.
const usagePurposes = computed(() => {
  const agg = {}
  for (const d of usage.value?.days || []) {
    for (const [purpose, v] of Object.entries(d.byPurpose || {})) {
      const slot = agg[purpose] || (agg[purpose] = { calls: 0, tokens: 0, cost: null })
      slot.calls += v.calls || 0
      slot.tokens += v.tokens || 0
      if (v.costUsd != null) slot.cost = (slot.cost || 0) + v.costUsd
    }
  }
  return Object.entries(agg)
    .map(([purpose, v]) => ({ purpose, label: PURPOSE_LABELS[purpose] || purpose, ...v }))
    .sort((a, b) => b.tokens - a.tokens || a.label.localeCompare(b.label))
})
const priceRows = computed(() => Object.keys(usagePrices.value))
const usageHasPrices = computed(() =>
  Object.values(usage.value?.prices || {}).some((e) => e && (e.in != null || e.out != null)))

function fmtTokens(n) { return (n || 0).toLocaleString() }
function fmtCost(c) { return c == null ? '' : '$' + c.toFixed(c < 0.01 ? 4 : 2) }

async function saveUsage() {
  usageSaving.value = true; usageMsg.value = ''
  try {
    const raw = String(usageBudget.value).trim()
    let budget = null
    if (raw !== '') {
      budget = Number(raw)
      if (!Number.isInteger(budget) || budget < 0) {
        throw new Error('the daily budget must be a whole number of tokens, 0 or more')
      }
    }
    const prices = {}
    for (const [p, v] of Object.entries(usagePrices.value)) {
      const entry = {}
      for (const side of ['in', 'out']) {
        const s = String(v[side] ?? '').trim()
        if (s === '') continue                       // missing rate = unknown
        const n = Number(s)
        if (!Number.isFinite(n) || n < 0) {
          throw new Error(`${providerLabels[p] || p}: the ${side === 'in' ? 'input' : 'output'}`
            + ' price must be a number, 0 or more ($ per 1M tokens)')
        }
        entry[side] = n
      }
      if (Object.keys(entry).length) prices[p] = entry
    }
    // The same PUT the provider form uses: budget/prices live on the assistant
    // settings row, and the endpoint applies whichever fields the body carries.
    // A blank budget / emptied table clears the stored value.
    await api.put('/assistant/settings', { dailyBudgetTokens: budget, tokenPrices: prices })
    await loadUsage()   // re-read: costs must be recomputed at the new prices
    usageMsg.value = '✓ Saved'
  } catch (e) { usageMsg.value = '⚠️ ' + (e.message || 'save failed') } finally { usageSaving.value = false }
}

// ── Retention, export and erase (privacy controls on the usage panel) ────────
// keepDays: how many days of the ledger to keep. Saved on its own PUT and
// deliberately NOT part of the AICFG sync string above — that carries provider
// config between apps, retention is a per-install privacy policy.
const keepDays = ref('')
const keepSaving = ref(false)
const keepMsg = ref('')

async function saveKeepDays() {
  keepSaving.value = true; keepMsg.value = ''
  try {
    // The raw input string goes as-is: blank stores 0 (keep forever), anything
    // else must be a whole number >= 0 or the backend answers 422.
    await api.put('/assistant/settings', { aiUsageKeepDays: String(keepDays.value).trim() })
    await loadSettings()   // re-read so the field shows the stored canonical value
    keepMsg.value = '✓ Saved'
  } catch (e) { keepMsg.value = '⚠️ ' + (e.message || 'save failed') } finally { keepSaving.value = false }
}

// CSV export: api.get returns TEXT for non-JSON responses, so the CSV
// attachment arrives as a string. A plain <a href> cannot fetch it — the token
// travels in the Authorization header, not a cookie — so the text goes through
// the api helper and is handed to the browser as a Blob download (the same
// idiom as Database.vue's exports).
const usageExporting = ref(false)
async function downloadUsageCsv() {
  usageExporting.value = true
  try {
    const csv = await api.get('/assistant/usage?format=csv')
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }))
    const a = document.createElement('a')
    a.href = url; a.download = 'edibl-ai-usage.csv'; a.click()
    URL.revokeObjectURL(url)
  } catch (e) { ui.error(e.message || 'Could not download the CSV') } finally { usageExporting.value = false }
}

// Erase: the whole-instance ledger (every household's rows, like the backup.db
// download) and irreversible — hence the native confirm, the same pattern as
// Stock.vue's removals. /me does not expose instance-admin, so the button stays
// visible for everyone and the server's 403 surfaces as an error toast.
const usageErasing = ref(false)
async function eraseUsage() {
  if (!confirm('Erase all AI usage history? This cannot be undone.')) return
  usageErasing.value = true
  try {
    const r = await api.del('/assistant/usage')
    ui.success(`Erased AI usage history — ${r.deleted ?? 0} row(s) deleted.`)
    await loadUsage()
  } catch (e) { ui.error(e.message || 'Could not erase AI usage history') } finally { usageErasing.value = false }
}
</script>

<template>
  <div class="page-head"><h1>⚙️ Settings</h1></div>

  <div class="card">
    <h2>Chat assistant</h2>
    <div v-if="s">
      <p class="muted" style="margin-top:0">Pick the LLM that powers the chat &amp; receipt extraction. Set it here, or in Home Assistant → <strong>Settings → Add-ons → Edibl → Configuration</strong> — either is remembered.
        <span v-if="s.source==='addon'"> Currently from the add-on config.</span>
        <span v-else-if="s.source==='ui'"> Currently set here (overrides the add-on config).</span>
      </p>
      <p class="muted" style="font-size:.8rem;margin-top:-6px">
        Saved here, changes apply immediately. Changing the add-on
        <strong>Configuration</strong> tab instead needs an add-on restart to take effect.</p>
      <div class="row wrap" style="gap:8px;margin-bottom:12px">
        <span class="badge" :class="s.enabled ? 'fresh' : 'expired'">{{ s.enabled ? 'connected' : 'not configured' }}</span>
        <span v-if="s.enabled" class="chip">{{ s.tools ? 'full chat CRUD' : 'completion-only' }}</span>
      </div>

      <!-- Shown whenever the owner opted into plain-HTTP LAN base URLs, whatever
           the provider or saved URL is. -->
      <InsecureLanNotice :allow-insecure-lan="allowInsecureLan" />

      <label class="row" style="gap:8px;align-items:center;margin-bottom:12px">
        <input type="checkbox" style="width:auto" :checked="chatStreamDefault" :disabled="chatSaving"
          @change="saveChatDefault($event.target.checked)" />
        <span>Stream chat responses by default
          <span class="muted" style="font-size:.8rem">— show replies as they're written, instead of all at once</span></span>
      </label>

      <label class="field"><span>Provider</span>
        <select v-model="form.provider">
          <option v-for="p in s.providers" :key="p" :value="p">{{ providerLabels[p] || p }}</option>
        </select></label>

      <template v-if="form.provider && form.provider !== 'homeassistant'">
        <label class="field"><span>Base URL</span>
          <input v-model="form.baseUrl" :placeholder="conn?.defaultUrl || ''" @change="canList && loadModels()" /></label>

        <label v-if="showKey" class="field">
          <span>API key {{ needsKey ? '' : '(optional)' }} {{ s.hasKeys?.[form.provider] ? '— saved, leave blank to keep' : '' }}</span>
          <input v-model="form.apiKey" type="password" :placeholder="s.hasKeys?.[form.provider] ? '•••••••••• saved' : (needsKey ? 'sk-…' : 'only if your Ollama needs one')" /></label>
        <AiKeyNote :note="chatKeyNote" :older-url="olderUrl(form, conn)" :busy="saving"
          @confirm="save({ confirmKey: true })" @use-url="form.baseUrl = conn.olderUrl"
          @skip-url="form.olderUrlDone = true" />

        <label class="field"><span>Model
            <button v-if="canList" class="ghost sm" type="button" style="float:right;padding:0 6px"
              :disabled="loadingModels" @click="loadModels">{{ loadingModels ? '…' : '↻ Load models' }}</button></span>
          <input v-model="form.model" list="assistant-models" :placeholder="def.model || 'model name'" />
          <datalist id="assistant-models"><option v-for="m in models" :key="m" :value="m" /></datalist></label>
        <ModelNotice v-if="sameServer(form, s)" v-model="form.model" :notice="s.modelNotice"
          :saved="s.model" />
        <p v-if="modelsMsg" class="muted" style="font-size:.8rem;margin-top:-6px">{{ modelsMsg }}</p>
      </template>

      <template v-else-if="form.provider === 'homeassistant'">
        <p class="muted" style="font-size:.85rem;margin-top:-4px">
          Reuses Home Assistant's own conversation agent — no URL or key needed. Completion-only (great for receipt extraction; full chat-CRUD needs ollama/openai/anthropic).
        </p>
        <label class="field"><span>Conversation agent (optional)</span>
          <input v-model="form.agentId" placeholder="e.g. conversation.ollama — blank = HA default" /></label>
      </template>

      <div class="row wrap" style="justify-content:flex-end;align-items:center;gap:10px;margin-top:6px">
        <span v-if="saved" class="muted" style="font-size:.85rem">{{ saved }}</span>
        <button v-if="form.provider && form.provider !== 'homeassistant'" class="secondary sm"
          :disabled="testing" @click="testConnection">{{ testing ? 'Testing…' : 'Test connection' }}</button>
        <button v-if="s.source==='ui'" class="ghost sm" :disabled="saving" @click="resetSettings"
          title="Discard the value set here and use the add-on / env config">↩ Reset to add-on default</button>
        <button :disabled="saving" @click="save()">{{ saving ? 'Saving…' : 'Save' }}</button>
      </div>
      <p v-if="testMsg" :class="testing ? 'muted' : (testOk ? 'verdict-ok' : 'verdict-err')"
        style="font-size:.85rem;margin:8px 0 0">{{ testMsg }}</p>
    </div>
    <div v-else class="muted">Loading…</div>
  </div>

  <div class="card">
    <h2>📊 AI usage</h2>
    <p class="muted" style="margin-top:0">What this household's AI has consumed — every chat reply,
      receipt scan and background job is metered. Set a <strong>daily budget</strong> to pause
      background AI jobs once the day's tokens run out (chat is never blocked), and
      <strong>token prices</strong> to turn usage into an estimated cost.</p>
    <p v-if="usageErr" class="muted">⚠️ {{ usageErr }}</p>
    <template v-else-if="usage">
      <div class="stat-grid" style="margin-bottom:6px">
        <div v-for="w in usageSummary" :key="w.name" class="stat">
          <div class="value">{{ fmtTokens(w.tokens) }}</div>
          <div class="label">{{ w.name }} · tokens</div>
          <div v-if="w.cost != null" class="label">est. {{ fmtCost(w.cost) }}</div>
        </div>
      </div>
      <p v-if="!usageHasPrices" class="muted" style="font-size:.8rem;margin-top:0">
        No token prices set — usage is counted in tokens only, with no cost.</p>

      <h3 style="margin:16px 0 6px">Budget &amp; prices</h3>
      <label class="field"><span>Daily token budget
        <span class="muted" style="font-size:.8rem">— background AI jobs pause when today's usage
          reaches it; blank = no limit</span></span>
        <input v-model="usageBudget" type="number" min="0" step="1" placeholder="e.g. 50000" /></label>
      <div class="muted" style="font-size:.8rem;margin:2px 0 6px">Token prices — dollars per 1M tokens:</div>
      <div v-for="p in priceRows" :key="p" class="row price-row" style="gap:8px;align-items:center;margin-bottom:6px">
        <span style="flex:0 0 170px;font-size:.9rem">{{ providerLabels[p] || p }}</span>
        <input v-model="usagePrices[p].in" type="number" min="0" step="any" style="flex:1"
               :aria-label="(providerLabels[p] || p) + ' input price per 1M tokens'" placeholder="input $/1M" />
        <input v-model="usagePrices[p].out" type="number" min="0" step="any" style="flex:1"
               :aria-label="(providerLabels[p] || p) + ' output price per 1M tokens'" placeholder="output $/1M" />
      </div>
      <div class="row" style="justify-content:flex-end;align-items:center;gap:10px;margin-top:8px">
        <span v-if="usageMsg" class="muted" style="font-size:.85rem">{{ usageMsg }}</span>
        <button :disabled="usageSaving" @click="saveUsage">{{ usageSaving ? 'Saving…' : 'Save budget &amp; prices' }}</button>
      </div>

      <h3 style="margin:18px 0 6px">Last 30 days by purpose</h3>
      <table v-if="usagePurposes.length">
        <thead><tr><th>Purpose</th><th>Calls</th><th>Tokens</th><th>Est. cost</th></tr></thead>
        <tbody>
          <tr v-for="r in usagePurposes" :key="r.purpose">
            <td>{{ r.label }}</td>
            <td>{{ fmtTokens(r.calls) }}</td>
            <td>{{ fmtTokens(r.tokens) }}</td>
            <td>{{ r.cost != null ? fmtCost(r.cost) : '—' }}</td>
          </tr>
        </tbody>
      </table>
      <p v-else class="muted">No AI usage recorded in the last 30 days.</p>

      <h3 style="margin:18px 0 6px">Retention</h3>
      <label class="field"><span>Keep usage history for
        <span class="muted" style="font-size:.8rem">— days; blank = keep forever</span></span>
        <input v-model="keepDays" type="number" min="0" step="1" placeholder="blank = keep forever" /></label>
      <p class="muted" style="font-size:.8rem;margin:2px 0 6px">Rows older than N days are deleted
        as new usage is recorded. The token lines in the log files are already scrubbed and age out
        with the logs — this table is the durable copy.</p>
      <div class="row" style="justify-content:flex-end;align-items:center;gap:10px;margin-top:6px">
        <span v-if="keepMsg" class="muted" style="font-size:.85rem">{{ keepMsg }}</span>
        <button class="secondary sm" :disabled="keepSaving" @click="saveKeepDays">{{ keepSaving ? 'Saving…' : 'Save retention' }}</button>
      </div>

      <h3 style="margin:18px 0 6px">Export &amp; erase</h3>
      <div class="row wrap" style="gap:8px;align-items:center">
        <button class="secondary" :disabled="usageExporting" @click="downloadUsageCsv">{{ usageExporting ? 'Preparing…' : 'Download CSV' }}</button>
        <button class="ghost sm" style="color:var(--danger)" :disabled="usageErasing" @click="eraseUsage">{{ usageErasing ? 'Erasing…' : 'Erase AI usage history' }}</button>
        <span class="muted" style="font-size:.8rem">The CSV covers the last 30 days, like the table
          above. Erasing clears the whole ledger — every household — and cannot be undone.</span>
      </div>
    </template>
    <div v-else class="muted">Loading…</div>
  </div>

  <div class="card">
    <h2>AI for background tasks</h2>
    <p class="muted" style="margin-top:0">Run background jobs on a different model — and a
      different <strong>server</strong> — from chat. The usual setup is a fast hosted model for
      chat and a small local model on your own machine for the slow bulk work, which can take as
      long as it likes because nobody is waiting on it. <strong>Same as chat</strong> uses the
      provider above (add a model to just change the model). A per-run choice (on the job
      buttons) still wins. Switching to a hosted provider uses that provider's own saved key
      unless you set one here.</p>
    <div v-for="area in JOB_AREAS" :key="area.k" style="margin-bottom:14px">
      <div class="muted" style="font-size:.85rem;font-weight:600;margin-bottom:4px">{{ area.l }}</div>
      <div class="row" style="gap:8px">
        <select v-model="jobAi[area.k].provider" style="flex:1"
                @change="jobProviderChanged(area.k)">
          <option value="">Same as chat</option>
          <option v-for="p in ['ollama','openai','anthropic','homeassistant']" :key="p" :value="p">
            {{ providerLabels[p] || p }}
          </option>
        </select>
        <select v-if="jobModels[area.k].length" v-model="jobAi[area.k].model" style="flex:1">
          <option value="">Default model</option>
          <option v-for="m in jobModels[area.k]" :key="m" :value="m">{{ m }}</option>
          <option v-if="jobAi[area.k].model && !jobModels[area.k].includes(jobAi[area.k].model)"
                  :value="jobAi[area.k].model">{{ jobAi[area.k].model }} (current)</option>
        </select>
        <input v-else v-model="jobAi[area.k].model" placeholder="model (optional)" style="flex:1" />
        <button type="button" class="secondary sm" :disabled="jobModelsLoading[area.k]"
                @click="listJobModels(area.k)">{{ jobModelsLoading[area.k] ? '…' : 'List' }}</button>
      </div>
      <ModelNotice v-if="sameServer(jobAi[area.k], jobSaved[area.k])" v-model="jobAi[area.k].model"
        :notice="jobSaved[area.k].modelNotice" :saved="jobSaved[area.k].model" />
      <!-- Its own server + key. Blank = the same one chat uses. -->
      <div v-if="jobAi[area.k].provider" class="row job-row" style="gap:8px;margin-top:6px">
        <input v-model="jobAi[area.k].baseUrl" style="flex:2"
               :placeholder="jobAi[area.k].apiKey || jobConn(area.k)?.ownKey
                 ? `server (blank = ${jobConn(area.k)?.defaultUrl})`
                 : 'server, e.g. http://192.168.1.50:11434 (blank = same as chat)'" />
        <input v-model="jobAi[area.k].apiKey" type="password" style="flex:1"
               :placeholder="jobAi[area.k].apiKeySet
                 ? '•••• (saved — leave blank to keep)' : 'API key (optional)'" />
        <button v-if="jobAi[area.k].apiKeySet" type="button" class="secondary sm"
                @click="clearJobKey(area.k)">Clear</button>
      </div>
      <AiKeyNote :note="keyNote(jobAi[area.k], jobConn(area.k), providerLabels[jobAi[area.k].provider])"
        :older-url="olderUrl(jobAi[area.k], jobConn(area.k))" :busy="jobAiSaving"
        style="margin-top:6px" @confirm="saveJobAi(area.k)"
        @use-url="jobAi[area.k].baseUrl = jobConn(area.k).olderUrl"
        @skip-url="jobAi[area.k].olderUrlDone = true" />
    </div>
    <button :disabled="jobAiSaving" @click="saveJobAi()">{{ jobAiSaving ? 'Saving…' : 'Save' }}</button>
  </div>

  <div class="card">
    <h2>🔗 Sync AI settings to your other apps</h2>
    <p class="muted" style="margin-top:0">Running Edibl, HomeHoard and myMeal together? Copy your AI
      configuration here and paste it into the others so all three use the same provider, model,
      streaming and background-task choices. <strong>Your API key is left out by default</strong> — tick the
      box below to include it, or add each app’s key on its own Settings page.</p>
    <label class="row" style="gap:8px;align-items:center;margin-bottom:6px;font-size:.9rem">
      <input type="checkbox" v-model="syncIncludeKey" />
      <span>Also include my API key in the copied text</span>
    </label>
    <label v-if="syncIncludeKey" class="field" style="margin-bottom:6px">
      <span>API key to include</span>
      <input type="password" v-model="syncKey" autocomplete="off" placeholder="Paste the provider key to copy" /></label>
    <p v-if="syncIncludeKey" class="muted" style="font-size:.8rem;margin:0 0 10px">⚠️ Your API key will be
      embedded in the copied text — treat it like a password and only paste it into your own apps, then
      clear your clipboard.</p>
    <div class="row wrap" style="gap:8px;align-items:center;margin-bottom:12px">
      <button class="secondary" @click="copyAiSettings">📋 Copy AI settings</button>
      <span class="muted" style="font-size:.8rem">{{ syncIncludeKey ? 'Copies your settings and the key above.' : 'Copies everything except the API key.' }}</span>
    </div>
    <label class="field"><span>Paste settings from another app</span>
      <input v-model="syncPaste" placeholder="AICFG1:…" @keyup.enter="applyAiSettings" /></label>
    <div class="row" style="justify-content:flex-end;align-items:center;gap:10px;margin-top:2px">
      <span v-if="syncMsg" class="muted" style="font-size:.85rem">{{ syncMsg }}</span>
      <button :disabled="syncApplying || !syncPaste.trim()" @click="applyAiSettings">{{ syncApplying ? 'Applying…' : 'Apply' }}</button>
    </div>
  </div>

  <div class="card">
    <h2>myMeal</h2>
    <p class="muted" style="margin-top:0">Connect to <strong>myMeal</strong> (recipes &amp; meal plans). Edibl pulls the ingredients your planned meals need and reconciles them against what's actually in stock, so you see what to buy.</p>
    <div v-if="mm">
      <div class="row wrap" style="margin-bottom:10px">
        <button class="secondary sm" :disabled="mmBusy" @click="discoverMyMeal">🔍 Find myMeal add-on</button>
        <button class="secondary sm" :disabled="mmBusy" @click="diagnoseMyMeal" title="Show what discovery tried (for troubleshooting)">🔧 Diagnose</button>
      </div>
      <pre v-if="mmDiag" style="max-height:220px;overflow:auto;background:var(--surface-raised,#f6f6f6);padding:10px;border-radius:6px;font-size:.78rem;margin-bottom:10px">{{ mmDiag }}</pre>
      <div v-if="mmCandidates.length" class="row wrap" style="margin-bottom:10px;gap:6px">
        <button v-for="cnd in mmCandidates" :key="cnd.slug" class="chip" style="cursor:pointer;border:none"
          @click="useCandidate(cnd)">{{ cnd.name }} · {{ cnd.hostname }}:{{ cnd.port }}{{ cnd.running ? '' : ' (stopped)' }}</button>
      </div>
      <label class="field"><span>Paste a myMeal <strong>connect link</strong> (fills URL + token)</span>
        <input placeholder="mymeal-connect:… — from myMeal → Settings → Access &amp; keys"
          @change="(e)=>{ pasteMymealConnect(e.target.value); e.target.value='' }" /></label>
      <label class="field"><span>myMeal URL</span>
        <input v-model="mmForm.url" placeholder="http://mymeal:8000 or an add-on hostname" /></label>
      <label class="field"><span>API token {{ mm.hasToken ? '— saved, leave blank to keep' : '(optional)' }}</span>
        <input v-model="mmForm.token" type="password" :placeholder="mm.hasToken ? '•••••••••• saved' : 'token'" /></label>
      <div class="row wrap" style="align-items:center;gap:10px">
        <button :disabled="mmBusy" @click="saveMyMeal">Save</button>
        <button class="secondary" :disabled="mmBusy || !mmForm.url" @click="testMyMeal">Test connection</button>
        <button class="secondary" :disabled="mmBusy" @click="pullMyMeal">⬇️ Pull plan now</button>
        <span v-if="mmMsg" class="muted" style="font-size:.85rem">{{ mmMsg }}</span>
      </div>
    </div>
    <div v-else class="muted">Loading…</div>
  </div>

  <div class="card">
    <h2>✨ AI product descriptions</h2>
    <p class="muted" style="margin-top:0">Look products up online (Ollama web search) and store a short searchable
      description, so search finds them by what they actually are. Needs an Ollama search key
      (add-on option <code>ollama_search_key</code> / <code>EDIBL_OLLAMA_SEARCH_KEY</code>).
      Runs in the background — you can leave this page.</p>
    <button v-if="!enrichActive" class="secondary" :disabled="enrichStarting" @click="describeProducts">
      {{ enrichStarting ? 'Starting…' : 'Describe products missing a description' }}</button>
    <div v-else style="max-width:420px">
      <div class="muted" style="font-size:0.85rem;margin-bottom:6px">
        Describing… {{ enrichJob.done }}<span v-if="enrichJob.total">/{{ enrichJob.total }}</span> products</div>
      <progress :value="enrichJob.done" :max="enrichJob.total || 1" style="width:100%"></progress>
    </div>
  </div>

  <div class="card">
    <h2>AI organize</h2>
    <p class="muted" style="margin-top:0">Auto-categorize products and propose display
      families with your AI provider. Confident categories are applied automatically;
      the rest wait for your review, and your accept/reject choices teach later runs.</p>
    <div style="display:flex;gap:8px;max-width:520px;margin-bottom:10px">
      <label style="flex:2">
        <span class="muted" style="font-size:0.85rem">Note (optional guidance)</span>
        <input v-model="organizeForm.note" placeholder="e.g. treat spices as one family" style="width:100%;margin-top:4px" />
      </label>
      <label style="flex:1">
        <span class="muted" style="font-size:0.85rem">Model (optional)</span>
        <input v-model="organizeForm.model" placeholder="override model" style="width:100%;margin-top:4px" />
      </label>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
      <button class="secondary" :disabled="catStarting || catActive" @click="startCategorize(organizeBody())">
        {{ catActive ? `Categorizing… ${catJob.done}/${catJob.total || '…'}` : 'Auto-categorize products' }}
      </button>
      <button class="secondary" :disabled="cluStarting || cluActive" @click="startCluster(organizeBody())">
        {{ cluActive ? 'Finding families…' : 'Propose families' }}
      </button>
      <router-link to="/review" class="muted" style="font-size:.9rem">Review suggestions →</router-link>
    </div>
    <label class="row" style="gap:8px;align-items:center;margin-top:14px">
      <input type="checkbox" style="width:auto" :checked="autoChore.enabled" :disabled="choreSaving"
        @change="saveAutoChore($event.target.checked)" />
      <span>Run AI chores automatically every day
        <span class="muted" style="font-size:.8rem">— categorize and describe products without being
          asked; one run per day, paused when the daily AI budget is reached</span></span>
    </label>
    <p class="muted" style="font-size:.85rem;margin:6px 0 0">Last chore:
      {{ autoChore.lastRun ? ago(autoChore.lastRun) : 'never' }}</p>
  </div>

  <div class="card">
    <h2>Update existing data</h2>
    <p class="muted" style="margin-top:0">Reprocess items you added earlier with the current
      logic — re-classify anything stuck in “other”, group them into families, and fix estimated
      expiries. Categories and dates you set yourself are never changed. Safe to run again.</p>
    <button class="secondary" :disabled="reproActive" @click="startReprocess()">
      {{ reproActive ? `Updating… ${reproJob.done}/${reproJob.total || '…'}` : 'Update existing data' }}
    </button>
    <progress v-if="reproActive" :value="reproJob.done" :max="reproJob.total || 1"
              style="width:100%;max-width:520px;margin-top:8px"></progress>
  </div>

  <div class="card">
    <h2>Recent activity</h2>
    <p class="muted" style="margin-top:0">The latest background AI jobs — what ran and what it did.</p>
    <p v-if="activityErr" class="muted">⚠️ {{ activityErr }}</p>
    <template v-if="activity">
      <p v-if="!activity.length" class="muted">No jobs yet.</p>
      <ul v-else class="activity-list">
        <li v-for="j in activity" :key="j.id">
          <span class="activity-kind">{{ PURPOSE_LABELS[j.kind] || j.kind }}</span>
          <span class="badge" :class="{ fresh: j.status === 'done', expired: j.status === 'error' }"
            >{{ ACTIVITY_STATUS[j.status] || j.status }}</span>
          <span class="activity-text">{{ j.summary || j.error || ACTIVITY_STATUS[j.status] || j.status }}</span>
          <span class="muted activity-time">{{ ago(j.updatedAt || j.createdAt) }}</span>
        </li>
      </ul>
    </template>
    <div v-else-if="!activityErr" class="muted">Loading…</div>
  </div>
</template>

<style scoped>
/* Four controls per area is fine on a desktop and unusable on a phone — the
   server URL truncates to "http://192.168.1.5". Stack them. */
@media (max-width: 560px) {
  .job-row { flex-direction: column; align-items: stretch; }
  .job-row > * { width: 100%; flex: none !important; }
  /* Price rows: the provider label takes a full line, the two rate inputs
     share the next one — three 170px+ columns do not fit a phone. */
  .price-row { flex-wrap: wrap; }
  .price-row > span { flex: 1 0 100%; }
}
/* Mimic myMeal's Settings: calm single-column forms — field controls sit at a
   readable width instead of stretching the whole card — and non-muted labels. */
.card .field input:not([type="checkbox"]):not([type="file"]),
.card .field select,
.card .field textarea {
  max-width: 520px;
}
.card label.field > span { color: var(--text); font-size: .84rem; }
/* Test-connection verdict: green once the provider answered, red with the fix. */
.verdict-ok { color: var(--success); }
.verdict-err { color: var(--danger); }
/* Recent activity feed: one row per job — kind, status pill, summary, time.
   Same list idiom as Insights' nudges (hairline separators, no bullets). */
.activity-list { list-style:none; margin:6px 0 0; padding:0; }
.activity-list li { display:flex; align-items:baseline; gap:8px; padding:7px 0;
  border-top:1px solid var(--border); font-size:.9rem; }
.activity-list li:first-child { border-top:none; }
.activity-kind { font-weight:600; }
.activity-text { flex:1; min-width:0; }
.activity-time { font-size:.8rem; white-space:nowrap; }
</style>

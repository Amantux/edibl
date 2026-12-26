<script setup>
import { ref, computed, reactive, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '../api'
import { askEdibl } from '../chat'
import { ui } from '../ui'
import { useLiveRefresh } from '../live'
import { useToss } from '../composables/useToss'
import AddStockModal from '../components/AddStockModal.vue'
import AllergenPanel from '../components/AllergenPanel.vue'
import ProductFood from '../components/ProductFood.vue'
import { downscale } from '../utils/photo'
import { rememberedLine } from '../utils/remembered'

const { tossing, canToss, tossLot } = useToss()
const addInitialName = ref('')
const groups = ref([])            // grouped view (all stock)
const flatItems = ref([])         // freezer / wine views
const suggest = ref({ categories: [], units: [], families: [], freshness: [], storageMethods: [], names: [] })
const locations = ref([])
const loading = ref(true)
const filter = ref({ view: 'all', groupBy: 'family' })
const expanded = reactive({})
const GROUP_BYS = [['family', 'Family'], ['category', 'Category'], ['location', 'Location']]
const showAdd = ref(false)
const showBulk = ref(false)
const assistantCfg = ref({ enabled: false })
const receiptText = ref('')
const extracting = ref(false)
const consumeFor = ref(null)
const consumeQty = ref(null)
const bulk = ref(blankBulk())

// ── Task-first landing: omnibox + smart lists + focus ────────────────────────
const omniQuery = ref('')
const focus = ref('all')          // all | expiring | open | low
const reorder = ref([])           // GET /shopping/reorder suggestions
// The condition scale appropriate to the item's category (produce → ripeness,
// bakery → staleness, …); updates live as classify fills the category.
const route = useRoute()

// Every active lot flattened out of the grouped payload (for focused lists).
const allLots = computed(() => groups.value.flatMap((g) => g.lots || []))
const q = computed(() => omniQuery.value.trim().toLowerCase())
const calledSo = (s) => (s.product?.otherNames || []).some((n) => n.toLowerCase().includes(q.value))
function lotMatchesQuery(s) {
  if (!q.value) return true
  return calledSo(s) || (s.product?.name || '').toLowerCase().includes(q.value) ||
    (s.groupKey || '').toLowerCase().includes(q.value)
}
const expiringLots = computed(() =>
  allLots.value.filter((s) => ['expiring', 'expired'].includes(s.expiryStatus)))
const openLots = computed(() => allLots.value.filter((s) => s.packageState === 'opened'))
// Lots whose location was a low-confidence auto-guess at ingestion — need confirming.
const toPlaceLots = computed(() => allLots.value.filter((s) => s.locationEstimated))
const focusedLots = computed(() => {
  const base = focus.value === 'expiring' ? expiringLots.value
    : focus.value === 'open' ? openLots.value
      : focus.value === 'toplace' ? toPlaceLots.value : allLots.value
  return base.filter(lotMatchesQuery)
})
// Re-bucket the flattened lots by category/location entirely client-side (the server
// always groups by family); family falls through to the richer server payload.
function _regroup(lots, keyOf) {
  const map = new Map()
  for (const s of lots) {
    const k = keyOf(s) || '—'
    let g = map.get(k)
    if (!g) {
      g = { group: k, category: '', products: new Set(), lots: [], lotCount: 0,
        expiring: 0, expired: 0, nextExpiry: null, nextExpiryStatus: 'unknown' }
      map.set(k, g)
    }
    g.lots.push(s); g.lotCount++
    if (s.product?.name) g.products.add(s.product.name)
    if (s.expiryStatus === 'expiring') g.expiring++
    else if (s.expiryStatus === 'expired') g.expired++
    if (s.expiryDate && (!g.nextExpiry || s.expiryDate < g.nextExpiry)) {
      g.nextExpiry = s.expiryDate; g.nextExpiryStatus = s.expiryStatus
    }
  }
  return [...map.values()].map((g) => ({
    ...g, products: [...g.products].sort(), productCount: g.products.size,
    summary: `${g.lotCount} lot${g.lotCount > 1 ? 's' : ''}`,
  })).sort((a, b) => a.group.localeCompare(b.group))
}
const displayGroups = computed(() => {
  if (filter.value.groupBy === 'category') return _regroup(allLots.value, (s) => s.product?.category)
  if (filter.value.groupBy === 'location') return _regroup(allLots.value, (s) => s.location?.name)
  return groups.value
})
const groupsFiltered = computed(() =>
  !q.value ? displayGroups.value
    : displayGroups.value.filter((g) => g.group.toLowerCase().includes(q.value) ||
      (g.products || []).some((n) => n.toLowerCase().includes(q.value)) || (g.lots || []).some(calledSo)))

// Freshness split for the mini distribution bar (fresh = the remainder).
function freshBar(g) {
  const total = g.lotCount || 1
  const expired = g.expired || 0, expiring = g.expiring || 0
  const fresh = Math.max(0, total - expired - expiring)
  return { fresh: (fresh / total) * 100, expiring: (expiring / total) * 100,
    expired: (expired / total) * 100 }
}

// ★ per-product staple toggle → PUT /products/<id> (auto-restocks the list server-side).
async function toggleStaple(product) {
  if (!product?.id) return
  const next = !product.staple
  for (const s of allLots.value) if (s.product?.id === product.id) s.product.staple = next
  try {
    await api.put(`/products/${product.id}`, { staple: next })
    ui.success(next ? `Marked ${product.name} as a staple` : `${product.name} is no longer a staple`)
  } catch (e) {
    for (const s of allLots.value) if (s.product?.id === product.id) s.product.staple = !next
    ui.error(e.message || 'Could not update staple.')
  }
}
const smart = computed(() => ({
  expiring: expiringLots.value,
  open: openLots.value,
  toplace: toPlaceLots.value,
  low: reorder.value,
}))
async function loadReorder() {
  try { reorder.value = (await api.get('/shopping/reorder')).suggestions || [] } catch (e) { reorder.value = [] }
}
// Products nobody has said what food they are. The card is gone at zero.
const toMatch = ref(0)
async function loadToMatch() {
  try { toMatch.value = (await api.get('/products/food-queue?limit=0')).total || 0 } catch (e) { toMatch.value = 0 }
}
// AI/vision detections staged for review (ADR-0004).
const detections = ref([])
async function loadDetections() {
  try { detections.value = (await api.get('/stock/detections')).detections || [] } catch (e) { detections.value = [] }
}
async function confirmDetection(d) {
  try {
    await api.post(`/stock/detections/${d.id}/confirm`, { quantity: d.quantity, unit: d.unit })
    ui.success(`Added ${d.name}.`)
    deselectDet(d.id)
    await Promise.all([loadDetections(), refresh()])
    if (!detections.value.length) focus.value = 'all'
  } catch (e) { ui.error(e.message || 'Could not add.') }
}
async function dismissDetection(d) {
  try { await api.post(`/stock/detections/${d.id}/dismiss`); deselectDet(d.id); await loadDetections()
    if (!detections.value.length) focus.value = 'all' } catch (e) { ui.error(e.message) }
}
// Review-queue multi-select → sign off + bulk-ingest in one action.
const selectedDet = ref(new Set())
function deselectDet(id) {           // keep the selection in sync when a row leaves
  if (!selectedDet.value.has(id)) return
  const s = new Set(selectedDet.value); s.delete(id); selectedDet.value = s
}
function toggleDet(id) {
  const s = new Set(selectedDet.value)      // reassign so Vue tracks the change
  s.has(id) ? s.delete(id) : s.add(id)
  selectedDet.value = s
}
const allDetSelected = computed(() =>
  detections.value.length > 0 && detections.value.every((d) => selectedDet.value.has(d.id)))
function toggleAllDet() {
  selectedDet.value = allDetSelected.value
    ? new Set() : new Set(detections.value.map((d) => d.id))
}
async function confirmSelected() {
  const chosen = detections.value.filter((d) => selectedDet.value.has(d.id))
  if (!chosen.length) return
  // Send the reviewed measure (quantity + unit) as per-detection overrides.
  const overrides = {}
  for (const d of chosen) overrides[d.id] = { quantity: d.quantity, unit: d.unit }
  try {
    const r = await api.post('/stock/detections/confirm',
      { ids: chosen.map((d) => d.id), overrides })
    ui.success(`Signed off ${r.added} item(s)${r.skipped ? `, ${r.skipped} skipped` : ''}.`)
    selectedDet.value = new Set()
    await Promise.all([loadDetections(), refresh()])
    if (!detections.value.length) focus.value = 'all'
  } catch (e) { ui.error(e.message || 'Could not add the selected items.') }
}
function setFocus(f) { focus.value = focus.value === f ? 'all' : f }
// Omnibox: a plain query filters; an "add …" phrase opens Add; anything else asks Edibl.
function omniSubmit() {
  const v = omniQuery.value.trim()
  if (!v) return
  if (/^add\b/i.test(v)) { openAdd(v.replace(/^add\s+/i, '')); return }
  askEdibl(v)
}
async function addToShopping(sug) {
  await api.post('/shopping', { name: sug.name, quantity: sug.suggestedQuantity,
    unit: sug.unit, source: 'low_stock', productId: sug.productId })
  flash(`Added ${sug.name} to the shopping list.`)
  await loadReorder()
}

// barcode

function blankBulk() {
  return { shared: { storageMethod: 'refrigerated', category: '', family: '', locationId: '', source: '' },
    rows: [{ name: '', quantity: 1, unit: 'count', storageMethod: '', confidence: null }] }
}

async function loadSuggest() {
  try { suggest.value = await api.get('/products/suggestions') } catch (e) { /* seeds fallback below */ }
  if (!suggest.value.storageMethods?.length) {
    const m = await api.get('/meta')
    suggest.value = { categories: m.categories, units: m.units, families: [],
      freshness: m.freshnessLevels || m.lifecycleStates || [], storageMethods: m.storageMethods, names: [] }
  }
}

async function load(silent = false) {
  if (!silent) loading.value = true
  if (filter.value.view === 'all') {
    groups.value = (await api.get('/stock/grouped')).groups
  } else {
    const path = filter.value.view === 'freezer' ? '/dashboard/freezer' : '/dashboard/wine'
    flatItems.value = (await api.get(path)).items
  }
  if (!silent) loading.value = false
}
// Live sync: refresh silently when the chat changes stock, the tab regains focus,
// or on a light poll (catches MCP / Home Assistant / other-device changes).
async function liveReload() {
  try { await Promise.all([load(true), loadReorder(), loadDetections(), loadToMatch()]) } catch (e) { /* silent */ }
}
useLiveRefresh(liveReload)
function openAdd(name = '') {
  addInitialName.value = name
  showAdd.value = true
}
// Where each known product mostly lives right now: product name → the location id
// holding the most of its active lots. Powers the "put it with the others" default.
// Server-side item-name autocomplete: as you type, ask the backend for matching
// product names (ranked by the matching service), debounced.

// Fill in what we already know about a named product (category/group/unit + where it
// usually lives), so a repeat item needs only a name + quantity. Only fills blanks.

// Contextualize a NEW item via the classifier (LLM when configured, else a keyword
// heuristic): auto-fill category / unit / storage / group / type so the user rarely
// needs "More options". Fills the default sentinels only — never clobbers real input.

onMounted(async () => {
  // Open the add modal IMMEDIATELY on a deep-link so it feels instant; the field
  // dropdowns then populate as their data arrives (below).
  if (route.query.add) openAdd()
  if (route.query.focus) focus.value = String(route.query.focus)
  // Fetch independent resources in parallel instead of a long await chain.
  try {
    const [locs, cfg] = await Promise.all([
      api.get('/locations'),
      api.get('/assistant/config').catch(() => ({ enabled: false })),
    ])
    locations.value = locs
    assistantCfg.value = cfg
    await Promise.all([loadSuggest(), load(), loadReorder(), loadDetections(), loadToMatch()])
  } catch (e) { ui.error(e.message || 'Could not load stock.') }
  if (route.query.reconcile) openReconcile(String(route.query.reconcile))  // from Locations
})

function applyExtracted(res, note) {
  if (res.error) { flash(res.error); return }
  if (!res.items?.length) { flash('No items found — check the input or add rows manually.'); return }
  bulk.value.rows = res.items.map((i) => ({
    name: i.name, quantity: i.quantity ?? 1, unit: i.unit || 'count',
    category: i.category || '', family: i.family || '', storageMethod: '',
    price: i.price ?? null, confidence: i.confidence ?? null }))
  flash(`Extracted ${res.items.length} items ${note} — review and Add all.`)
}
async function extractReceipt() {
  if (!receiptText.value.trim()) return
  if (!assistantCfg.value.enabled) { flash('Set an LLM provider in the add-on options to extract receipts.'); return }
  extracting.value = true
  try { applyExtracted(await api.post('/stock/extract', { text: receiptText.value }), 'from text') }
  catch (e) { flash('Extract failed: ' + (e.message || 'error')) } finally { extracting.value = false }
}
async function extractPhoto(e) {
  const file = e.target.files?.[0]; e.target.value = ''
  if (!file) return
  if (!assistantCfg.value.enabled) { flash('Set a provider with a vision model (gpt-6-luna / claude / llava) to read photos.'); return }
  extracting.value = true
  try {
    const b64 = await downscale(file, 1600, 0.8)
    applyExtracted(await api.post('/stock/extract', { image: b64, mediaType: 'image/jpeg' }), 'from photo')
  } catch (err) { flash('Photo extract failed: ' + (err.message || 'error')) } finally { extracting.value = false }
}

function toggle(key) { expanded[key] = !expanded[key] }
function flash(msg) { if (msg) ui.toast(msg) }
function expLabel(s) { return s.daysToExpiry == null ? '—' : (s.daysToExpiry < 0 ? 'expired' : s.daysToExpiry + 'd') }
function nextExp(g) {
  if (!g.nextExpiry) return '—'
  const d = Math.round((new Date(g.nextExpiry) - Date.now()) / 86400000)
  return d < 0 ? 'expired' : d + 'd'
}

async function refresh() { await loadSuggest(); await load() }

// barcode lookup / scan

// bulk
function addBulkRow() { bulk.value.rows.push({ name: '', quantity: 1, unit: 'count', storageMethod: '', confidence: null }) }
// Classify a manually-entered bulk row — fill its category/unit/storage if blank.
async function classifyBulkRow(row) {
  const name = (row.name || '').trim()
  if (!name || (row.category && row.storageMethod)) return
  try {
    const c = await api.post('/stock/classify', { name })
    if (!row.category) row.category = c.category
    if (!row.storageMethod) row.storageMethod = c.storageMethod
    if (!row.unit || row.unit === 'count') row.unit = c.unit
    if (!row.family && c.family) row.family = c.family  // generic group for this item
  } catch (e) { /* best-effort */ }
}
function pasteBulk(text) {
  const rows = text.split('\n').map((l) => l.trim()).filter(Boolean).map((l) => {
    const [name, qty, unit] = l.split(',').map((x) => (x || '').trim())
    return { name, quantity: Number(qty) || 1, unit: unit || 'count', storageMethod: '' }
  })
  if (rows.length) bulk.value.rows = rows
}
async function submitBulk() {
  const rows = bulk.value.rows.filter((r) => r.name.trim())
  if (!rows.length) return
  const shared = { ...bulk.value.shared }
  for (const k of ['locationId', 'category', 'family', 'source']) if (!shared[k]) delete shared[k]
  const res = await api.post('/stock/bulk', { shared, items: rows })
  showBulk.value = false; bulk.value = blankBulk(); receiptText.value = ''
  const said = (res.remembered || []).map((r) => rememberedLine(r, r.name)).join('\n')
  if (said) ui.info(said, { timeout: 12000 })
  else flash(`Added ${res.created} items.`)
  await refresh()
}
// Stage the parsed rows into the review queue instead of adding directly — for
// lower-confidence extractions you want to double-check first.
async function stageForReview() {
  const rows = bulk.value.rows.filter((r) => r.name.trim())
  if (!rows.length) return
  try {
    const r = await api.post('/stock/detect', { items: rows, source: 'receipt' })
    showBulk.value = false; bulk.value = blankBulk(); receiptText.value = ''
    ui.success(`${r.staged} item(s) sent to review.`); await loadDetections()
  } catch (e) { ui.error(e.message || 'Could not stage for review.') }
}

// consume with outcome + freshness
function openConsume(s) { consumeFor.value = s; consumeQty.value = s.quantity }
async function doConsume(outcome) {
  const name = consumeFor.value.product?.name || 'item'
  const res = await api.post(`/stock/${consumeFor.value.id}/consume`, { quantity: consumeQty.value, outcome })
  consumeFor.value = null
  if (res.insight) flash(res.insight)
  // Offer a one-tap Undo — reverses the exact ledger event, not a guess.
  if (res.eventId) ui.toast(`Used ${name}`, { action: { label: 'Undo', run: () => reverseEvent(res.eventId) } })
  await refresh()
}
// One-tap "Toss it" on an expiring smart-list row — the quick whole-lot path
// beside the consume sheet above (which stays the way to consume partly or
// pick an outcome). allLots is a computed, so the row is dropped from the
// group's lots array it came from and put back at the same index if the toss
// fails (the composable already toasted the error); on success a silent load
// keeps the group counts and expiry badges honest — /stock/grouped only
// returns active lots, so the tossed row stays gone. The reload handed to
// tossLot is what brings the row back after an Undo.
async function tossIt(s) {
  for (const g of groups.value) {
    const list = g.lots || []
    const idx = list.findIndex((x) => x.id === s.id)
    if (idx === -1) continue
    list.splice(idx, 1)
    const res = await tossLot(s, () => load(true))
    if (res.status === 'tossed') await load(true)
    else list.splice(idx, 0, s)
    return
  }
}
// Open a package (orthogonal to using it) — turns a sealed carton into an open one.
async function openPkg(s) { await api.post(`/stock/${s.id}/open`); await refresh() }
// Freeze / thaw — a preservation change that recomputes the effective shelf life.
async function freezeLot(s) { await api.post(`/stock/${s.id}/freeze`); flash('Frozen.'); await refresh() }
async function thawLot(s) { await api.post(`/stock/${s.id}/thaw`); flash('Thawed.'); await refresh() }

// ── Styled action sheet (replaces prompt/confirm for Correct/Split/Move) ─────
const sheetFor = ref(null)              // the lot whose actions are open
const sheetMode = ref('')               // '' menu | 'correct' | 'split' | 'move' | 'food'
const sheetVal = ref('')                // number input for correct/split
const sheetLoc = ref('')                // location select for move
// The product's label-allergen block, fetched when a sheet opens rather than
// carried on every lot in the list: it is ~1.6kB and the panel is read one item
// at a time. `undefined` = still loading, `null` = never screened (a real
// answer, and the panel says so), so the two must not be collapsed into one
// falsy check.
const sheetAllergens = ref(undefined)
const sheetPacks = ref(1)           // packs with a barcode of their own
const sheetShopPack = ref(false)
async function loadSheetAllergens(productId) {
  sheetAllergens.value = undefined
  sheetPacks.value = 1
  sheetShopPack.value = false
  if (!productId) { sheetAllergens.value = null; return }
  try {
    const p = await api.get(`/products/${productId}`)
    // A sheet closed or re-opened on another item while this was in flight must
    // not have someone else's allergens written into it.
    if (sheetFor.value?.product?.id === productId) { sheetAllergens.value = p?.allergens ?? null; sheetPacks.value = p?.packCount || 1; sheetShopPack.value = !!p?.shopPack }
  } catch (e) {
    // A failed fetch is NOT "nothing declared" — leave it unknown so the panel
    // renders its unscreened notice instead of an empty, reassuring one.
    if (sheetFor.value?.product?.id === productId) sheetAllergens.value = null
  }
}
function openSheet(s) { sheetFor.value = s; sheetMode.value = ''; sheetVal.value = ''; sheetLoc.value = s.location?.id || ''; loadSheetAllergens(s.product?.id) }
function closeSheet() { sheetFor.value = null; sheetMode.value = ''; sheetAllergens.value = undefined }
function sheetStart(mode) { sheetMode.value = mode; sheetVal.value = sheetFor.value?.quantity ?? '' }
// Compact nutrition line for the action sheet — per serving if known, else per 100.
const sheetNutrition = computed(() => {
  const n = sheetFor.value?.product?.nutrition
  const b = n && (n.perServing || n.per100)
  if (!b) return null
  const per = n.perServing ? (n.servingSize ? `per ${n.servingSize}` : 'per serving')
    : `per 100${n.basis === '100ml' ? 'ml' : 'g'}`
  const parts = []
  if (b.kcal != null) parts.push(`${Math.round(b.kcal)} kcal`)
  for (const [k, lab] of [['protein', 'P'], ['carbs', 'C'], ['fat', 'F']]) {
    if (b[k] != null) parts.push(`${lab} ${Math.round(b[k])}g`)
  }
  return parts.length ? { per, text: parts.join(' · ') } : null
})
async function sheetCommit() {
  const s = sheetFor.value
  if (!s) return
  try {
    if (sheetMode.value === 'correct') {
      await api.post(`/stock/${s.id}/adjust`, { quantity: Number(sheetVal.value), quantityKind: 'exact' })
      flash('Corrected.')
    } else if (sheetMode.value === 'split') {
      const r = await api.post(`/stock/${s.id}/split`, { quantity: Number(sheetVal.value) })
      if (r?.error) { flash(r.error); return }
      flash('Split off a new position.')
    } else if (sheetMode.value === 'move') {
      await api.post(`/stock/${s.id}/move`, { locationId: sheetLoc.value || null })
      flash('Moved.')
    }
    closeSheet(); await refresh()
  } catch (e) { flash(e.message || 'Action failed.') }
}
// Confirm an auto-guessed placement as-is → clears locationEstimated (colour normalises).
async function confirmPlacement(s) {
  try {
    await api.put(`/stock/${s.id}`, { locationId: s.location?.id || null })
    flash('Confirmed where it lives.'); await refresh()
  } catch (e) { flash(e.message || 'Could not confirm.') }
}
async function sheetDelete() {
  const s = sheetFor.value
  if (!s || !confirm(`Remove ${s.product?.name}? (No consumption logged — use "Use" for that.)`)) return
  await api.del('/stock/' + s.id); closeSheet(); await refresh()
}
// "Running low" — note it on the grocery list, tagged low, linked to the product.
async function markLow(s) {
  try {
    await api.post('/shopping', { name: s.product?.name || 'item', quantity: 1,
      unit: s.unit || 'count', source: 'low_stock', productId: s.product?.id, note: 'Running low' })
    flash(`Noted “${s.product?.name}” as low — added to the shopping list.`)
    closeSheet()
  } catch (e) { flash(e.message || 'Could not add to list.') }
}

// ── Reconcile a location: walk it, correct counts, mark missing, add found ───
const reconcileFor = ref(null)          // location object
const reconcileRows = ref([])           // [{ lot, count, missing }]
const reconcileAdds = ref([])           // [{ name, quantity, unit }]
async function openReconcile(locId) {
  const loc = locations.value.find((l) => l.id === locId) || locations.value[0]
  if (!loc) { flash('Add a location first.'); return }
  reconcileFor.value = loc
  const items = (await api.get(`/stock?locationId=${loc.id}`)).items || []
  reconcileRows.value = items.map((s) => ({ lot: s, count: s.quantity, missing: false }))
  reconcileAdds.value = []
}
function addReconcileRow() { reconcileAdds.value.push({ name: '', quantity: 1, unit: 'count' }) }
async function commitReconcile() {
  const counts = reconcileRows.value.filter((r) => !r.missing && Number(r.count) !== r.lot.quantity)
    .map((r) => ({ lotId: r.lot.id, quantity: Number(r.count) }))
  const missing = reconcileRows.value.filter((r) => r.missing).map((r) => r.lot.id)
  const additions = reconcileAdds.value.filter((a) => a.name.trim())
    .map((a) => ({ name: a.name.trim(), quantity: Number(a.quantity) || 1, unit: a.unit || 'count' }))
  try {
    const r = await api.post(`/locations/${reconcileFor.value.id}/reconcile`, { counts, missing, additions })
    reconcileFor.value = null
    if (r.batchId) ui.toast(r.summary || 'Reconciled.', { action: { label: 'Undo', run: () => reverseBatch(r.batchId) } })
    else ui.success(r.summary || 'Reconciled.')
    await refresh(); loadReorder()
  } catch (e) { flash(e.message || 'Reconcile failed.') }
}
async function reverseEvent(id) {
  try { await api.post(`/inventory/events/${id}/reverse`); ui.success('Undone.'); await refresh() }
  catch (e) { ui.error(e.message || 'Undo failed.') }
}
async function reverseBatch(id) {
  try { await api.post(`/inventory/reconciliations/${id}/reverse`); ui.success('Reconciliation undone.'); await refresh() }
  catch (e) { ui.error(e.message || 'Undo failed.') }
}
async function setFresh(s, freshness) { await api.put('/stock/' + s.id, { freshness }); await load() }
async function del(s) {
  if (!confirm(`Remove ${s.product?.name}?`)) return
  await api.del('/stock/' + s.id); await refresh()
}

const title = computed(() => filter.value.view === 'freezer' ? '❄️ Freezer & long-term' :
  filter.value.view === 'wine' ? '🍷 Wine & cellar' : 'Stock')
const count = computed(() => filter.value.view === 'all' ? groups.value.length : flatItems.value.length)
</script>

<template>
  <div class="page-head"><h1>{{ title }}</h1><span class="badge">{{ count }}</span>
    <div class="grow"></div>
    <button class="secondary" @click="showBulk = true">⧉ Bulk add</button>
    <button @click="openAdd()">＋ Add stock</button></div>

  <!-- Omnibox: search · add · ask -->
  <form class="omnibox" @submit.prevent="omniSubmit">
    <span aria-hidden="true">🔎</span>
    <input class="oi" v-model="omniQuery" placeholder="Search stock, or type a question / “add 2 L milk”…" />
    <button v-if="omniQuery" type="button" class="ghost sm" @click="omniQuery=''" aria-label="Clear">✕</button>
    <button type="button" class="secondary sm" @click="openAdd()">＋ Add</button>
    <button type="submit" class="secondary sm">Ask</button>
  </form>

  <!-- Smart lists: the answers you actually want -->
  <div class="smart-grid">
    <button class="smart bad" :class="{active:focus==='expiring'}" @click="setFocus('expiring')">
      <div class="st-top"><span class="st-n">{{ smart.expiring.length }}</span><span>⏰</span></div>
      <div class="st-title">Use it or lose it</div>
      <div class="st-peek">{{ smart.expiring.slice(0,3).map(s=>s.product?.name).join(' · ') || 'Nothing expiring soon' }}</div>
    </button>
    <button class="smart" :class="{active:focus==='open'}" @click="setFocus('open')">
      <div class="st-top"><span class="st-n">{{ smart.open.length }}</span><span>📭</span></div>
      <div class="st-title">Open packages</div>
      <div class="st-peek">{{ smart.open.slice(0,3).map(s=>s.product?.name).join(' · ') || 'Nothing opened' }}</div>
    </button>
    <button class="smart warn" :class="{active:focus==='low'}" @click="setFocus('low')">
      <div class="st-top"><span class="st-n">{{ smart.low.length }}</span><span>🛒</span></div>
      <div class="st-title">Running low</div>
      <div class="st-peek">{{ smart.low.slice(0,3).map(s=>s.name).join(' · ') || 'Set reorder levels on items' }}</div>
    </button>
    <button v-if="smart.toplace.length" class="smart warn" :class="{active:focus==='toplace'}" @click="setFocus('toplace')">
      <div class="st-top"><span class="st-n">{{ smart.toplace.length }}</span><span>📍</span></div>
      <div class="st-title">To place</div>
      <div class="st-peek">{{ smart.toplace.slice(0,3).map(s=>s.product?.name).join(' · ') || 'Confirm where these live' }}</div>
    </button>
    <button class="smart" @click="openReconcile()">
      <div class="st-top"><span class="st-n">✓</span><span>📋</span></div>
      <div class="st-title">Reconcile a place</div>
      <div class="st-peek">Walk a location and fix what's really there.</div>
    </button>
    <button v-if="detections.length" class="smart" :class="{active:focus==='review'}" @click="setFocus('review')">
      <div class="st-top"><span class="st-n">{{ detections.length }}</span><span>🔎</span></div>
      <div class="st-title">To review</div>
      <div class="st-peek">{{ detections.slice(0,3).map(d=>d.name).join(' · ') }}</div>
    </button>
    <router-link v-if="toMatch" to="/match-foods" class="smart" style="font-weight:600">
      <div class="st-top"><span class="st-n">{{ toMatch }}</span><span aria-hidden="true">🏷️</span></div>
      <div class="st-title">Match foods</div>
      <div class="st-peek">Say what each product is, for better recipe matches.</div>
    </router-link>
  </div>

  <div class="toolbar">
    <div class="seg">
      <button :class="{on:focus==='all' && filter.view==='all'}" @click="focus='all';filter.view='all';load()">All</button>
      <button :class="{on:focus==='expiring'}" @click="focus='expiring'">Expiring</button>
      <button :class="{on:focus==='open'}" @click="focus='open'">Open</button>
      <button :class="{on:focus==='low'}" @click="focus='low'">Low</button>
      <button v-if="toPlaceLots.length" :class="{on:focus==='toplace'}" @click="focus='toplace'">To place</button>
    </div>
    <div class="grow"></div>
    <div v-if="filter.view==='all' && focus==='all'" class="seg" role="group" aria-label="Group by">
      <button v-for="[k,label] in GROUP_BYS" :key="k" :class="{on:filter.groupBy===k}"
        :aria-pressed="filter.groupBy===k" @click="filter.groupBy=k">{{ label }}</button>
    </div>
    <select v-model="filter.view" style="width:auto" @change="focus='all';load()">
      <option value="all">Everything</option>
      <option value="freezer">Freezer</option>
      <option value="wine">Wine & alcohol</option>
    </select>
  </div>

  <div v-if="loading" class="muted">Loading…</div>

  <!-- Review queue: AI/vision detections awaiting confirm/dismiss -->
  <div v-else-if="focus==='review'" class="card tablewrap" style="padding:0">
    <div v-if="detections.length" class="row" style="justify-content:space-between;align-items:center;padding:10px 12px;gap:8px">
      <label class="muted sm" style="display:flex;align-items:center;gap:6px;margin:0">
        <input type="checkbox" :checked="allDetSelected" @change="toggleAllDet" /> Select all</label>
      <button class="sm" :disabled="!selectedDet.size" @click="confirmSelected">
        ✓ Sign off &amp; add{{ selectedDet.size ? ' ' + selectedDet.size : '' }}</button>
    </div>
    <table v-if="detections.length">
      <thead><tr><th></th><th>Detected item</th><th>Measure</th><th></th></tr></thead>
      <tbody>
        <tr v-for="d in detections" :key="d.id">
          <td><input type="checkbox" :checked="selectedDet.has(d.id)" @change="toggleDet(d.id)" :aria-label="'Select ' + d.name" /></td>
          <td><strong>{{ d.name }}</strong>
            <span v-if="d.confidence!=null" class="badge" :class="d.confidence<0.6 ? 'expiring' : ''"
              :title="d.confidence<0.6 ? 'low confidence — check this one' : 'detection confidence'">{{ Math.round(d.confidence*100) }}%</span>
            <span v-if="d.category" class="chip">{{ d.category }}</span>
            <span v-if="d.matchedProductName" class="muted" style="font-size:.75rem"> · already have “{{ d.matchedProductName }}”</span>
            <span class="muted" style="font-size:.72rem"> · via {{ d.source }}</span></td>
          <td style="white-space:nowrap">
            <input type="number" step="any" min="0" v-model.number="d.quantity" style="width:60px" aria-label="Quantity" />
            <input v-model="d.unit" list="dl-units" style="width:72px" aria-label="Unit" /></td>
          <td style="text-align:right;white-space:nowrap">
            <button class="sm" @click="confirmDetection(d)">Add</button>
            <button class="ghost sm" @click="dismissDetection(d)">Dismiss</button></td>
        </tr>
      </tbody>
    </table>
    <div v-else class="empty"><div class="ico">🔎</div><p>Nothing to review.</p></div>
  </div>

  <!-- Running-low (reorder) focus -->
  <div v-else-if="focus==='low'" class="card tablewrap" style="padding:0">
    <table v-if="reorder.length">
      <thead><tr><th>Item</th><th>Available</th><th>Threshold</th><th>Suggested</th><th></th></tr></thead>
      <tbody>
        <tr v-for="s in reorder" :key="s.productId">
          <td><strong>{{ s.name }}</strong> <span v-if="s.staple" class="chip">staple</span>
            <span v-if="s.uncertain" class="muted" title="some stock is an unknown amount">· ~</span></td>
          <td>{{ s.available }} {{ s.unit }}<span v-if="s.reserved" class="muted"> · {{ s.reserved }} reserved</span></td>
          <td class="muted">{{ s.threshold }}</td>
          <td>{{ s.suggestedQuantity }} {{ s.unit }}</td>
          <td style="text-align:right"><button class="sm" @click="addToShopping(s)">Add to list</button></td>
        </tr>
      </tbody>
    </table>
    <div v-else class="empty"><div class="ico">🛒</div><p>Nothing needs reordering.</p>
      <p class="muted">Set a minimum or reorder level on an item and it'll show up here.</p></div>
  </div>

  <!-- Focused flat list (expiring / open) -->
  <div v-else-if="focus!=='all'" class="card tablewrap" style="padding:0">
    <table v-if="focusedLots.length">
      <thead><tr><th>Item</th><th>Where</th><th>On hand</th><th>Expiry</th><th></th></tr></thead>
      <tbody>
        <tr v-for="s in focusedLots" :key="s.id">
          <td><strong>{{ s.product?.name }}</strong>
            <span v-if="s.packageState==='opened'" class="chip">open</span>
            <span v-if="s.freshness" class="chip">{{ s.freshness }}</span></td>
          <td class="muted"><span :class="{'loc-guess': s.locationEstimated}"
              :title="s.locationEstimated ? 'Auto-placed — confirm or change' : null">{{ s.location?.name || '—' }}<sup v-if="s.locationEstimated">?</sup></span><button
              v-if="s.locationEstimated" class="loc-ok" title="Confirm this is where it lives" @click.stop="confirmPlacement(s)">✓</button></td>
          <td>{{ s.quantityKind === 'exact' ? (s.quantity + ' ' + s.unit) : s.quantityText }}</td>
          <td><span class="badge" :class="s.expiryStatus" :title="s.expiryExplain">{{ expLabel(s) }}</span></td>
          <td style="text-align:right;white-space:nowrap">
            <button v-if="s.packageState === 'sealed'" class="ghost sm" @click="openPkg(s)">Open</button>
            <button class="secondary sm" @click="openConsume(s)">Use</button>
            <button v-if="focus === 'expiring' && canToss(s)" class="tonal sm"
              :disabled="tossing[s.id]" @click="tossIt(s)">Toss it</button>
            <button class="ghost sm" @click="openSheet(s)" title="More">⋯</button></td>
        </tr>
      </tbody>
    </table>
    <div v-else class="empty"><div class="ico">✨</div><p>Nothing here — nice.</p></div>
  </div>

  <!-- Grouped view (everything) -->
  <div v-else-if="filter.view==='all' && groupsFiltered.length" class="card tablewrap" style="padding:0">
    <table class="stock-grouped">
      <thead><tr><th>Group</th><th>Products</th><th>On hand</th><th>Next expiry</th><th></th></tr></thead>
      <tbody>
        <template v-for="g in groupsFiltered" :key="g.group">
          <tr class="grp clickable" @click="toggle(g.group)">
            <td><span class="caret">{{ expanded[g.group] ? '▾' : '▸' }}</span>
              <strong>{{ g.group }}</strong> <span v-if="g.category" class="chip">{{ g.category }}</span>
              <button v-if="g.productCount===1 && g.lots[0] && g.lots[0].product" class="star"
                :class="{on:g.lots[0].product.staple}" :aria-pressed="g.lots[0].product.staple"
                :aria-label="(g.lots[0].product.staple?'Unmark':'Mark')+' '+g.group+' as a staple'"
                :title="g.lots[0].product.staple ? 'Always in stock — tap to unmark' : 'Mark as always in stock'"
                @click.stop="toggleStaple(g.lots[0].product)">{{ g.lots[0].product.staple ? '★' : '☆' }}</button></td>
            <td class="muted">{{ g.products.join(', ') }}
              <span v-if="g.productCount > 1">· {{ g.productCount }} kinds</span></td>
            <td style="min-width:150px">{{ g.summary }}
              <div class="freshbar" :title="`${g.expired||0} expired · ${g.expiring||0} soon`">
                <span class="fb fresh" :style="{width:freshBar(g).fresh+'%'}"></span>
                <span class="fb soon" :style="{width:freshBar(g).expiring+'%'}"></span>
                <span class="fb bad" :style="{width:freshBar(g).expired+'%'}"></span></div></td>
            <td style="white-space:nowrap"><span class="badge" :class="g.nextExpiryStatus">{{ nextExp(g) }}</span>
              <span v-if="g.expiring || g.expired" class="muted" style="font-size:.7rem">
                {{ g.expired ? '· ' + g.expired + ' expired' : '· ' + g.expiring + ' soon' }}</span></td>
            <td></td>
          </tr>
          <tr v-for="(s, li) in (expanded[g.group] ? g.lots : [])" :key="s.id"
              class="lot" :class="{ 'lot-last': li === g.lots.length - 1 }">
            <td class="lot-name">{{ s.product?.name }}
              <button v-if="g.productCount>1 && s.product" class="star" :class="{on:s.product.staple}"
                :aria-pressed="s.product.staple"
                :aria-label="(s.product.staple?'Unmark':'Mark')+' '+s.product.name+' as a staple'"
                :title="s.product.staple ? 'Always in stock — tap to unmark' : 'Mark as always in stock'"
                @click.stop="toggleStaple(s.product)">{{ s.product.staple ? '★' : '☆' }}</button>
              <span v-if="s.freshness" class="chip">{{ s.freshness }}</span>
              <span v-if="s.attrs?.cut" class="muted"> · {{ s.attrs.animal }} {{ s.attrs.cut }}</span></td>
            <td class="muted"><span :class="{'loc-guess': s.locationEstimated}"
                :title="s.locationEstimated ? 'Auto-placed — confirm or change' : null">{{ s.location?.name || '—' }}<sup v-if="s.locationEstimated">?</sup></span><button
                v-if="s.locationEstimated" class="loc-ok" title="Confirm this is where it lives" @click.stop="confirmPlacement(s)">✓</button><span v-if="s.source" class="muted"> · {{ s.source }}</span><span v-if="s.addedBy" class="muted"> · 👤 {{ s.addedBy }}</span></td>
            <td>{{ s.quantityKind === 'exact' ? (s.quantity + ' ' + s.unit) : s.quantityText }}
              <span class="chip">{{ s.storageMethod.replace('_',' ') }}</span>
              <span v-if="s.packageState === 'opened'" class="chip">open</span></td>
            <td><span class="badge" :class="s.expiryStatus" :title="s.expiryExplain">{{ expLabel(s) }}</span>
              <span v-if="s.expiryEstimated" class="muted" style="font-size:.7rem"> est</span></td>
            <td style="text-align:right;white-space:nowrap">
              <button v-if="s.packageState === 'sealed'" class="ghost sm" @click="openPkg(s)">Open</button>
              <button class="secondary sm" @click="openConsume(s)">Use</button>
              <button class="ghost sm" @click="openSheet(s)" title="More actions">⋯</button></td>
          </tr>
        </template>
      </tbody>
    </table>
  </div>

  <!-- Flat view (freezer / wine) -->
  <div v-else-if="filter.view!=='all' && flatItems.length" class="card tablewrap" style="padding:0">
    <table>
      <thead><tr><th>Item</th><th>Where</th><th>Qty</th><th>Storage</th><th>Expiry</th><th></th></tr></thead>
      <tbody>
        <tr v-for="s in flatItems" :key="s.id">
          <td><strong>{{ s.product?.name }}</strong>
            <button v-if="s.product" class="star" :class="{on:s.product.staple}"
              :aria-pressed="s.product.staple"
              :aria-label="(s.product.staple?'Unmark':'Mark')+' '+s.product.name+' as a staple'"
              :title="s.product.staple ? 'Always in stock — tap to unmark' : 'Mark as always in stock'"
              @click="toggleStaple(s.product)">{{ s.product.staple ? '★' : '☆' }}</button>
            <span v-if="s.attrs?.cut" class="muted"> · {{ s.attrs.animal }} {{ s.attrs.cut }}</span></td>
          <td class="muted"><span :class="{'loc-guess': s.locationEstimated}"
              :title="s.locationEstimated ? 'Auto-placed — confirm or change' : null">{{ s.location?.name || '—' }}<sup v-if="s.locationEstimated">?</sup></span><button
              v-if="s.locationEstimated" class="loc-ok" title="Confirm this is where it lives" @click.stop="confirmPlacement(s)">✓</button><span v-if="s.addedBy" class="muted"> · 👤 {{ s.addedBy }}</span></td>
          <td>{{ s.quantityKind === 'exact' ? (s.quantity + ' ' + s.unit) : s.quantityText }}</td>
          <td><span class="chip">{{ s.storageMethod.replace('_',' ') }}</span>
            <span v-if="s.packageState === 'opened'" class="chip">open</span></td>
          <td><span class="badge" :class="s.expiryStatus" :title="s.expiryExplain">{{ expLabel(s) }}</span></td>
          <td style="text-align:right;white-space:nowrap">
            <button class="secondary sm" @click="openConsume(s)">Use</button>
            <button class="ghost sm" :aria-label="`Remove ${s.product?.name}`" @click="del(s)">✕</button></td>
        </tr>
      </tbody>
    </table>
  </div>

  <div v-else class="empty"><div class="ico">🥫</div><p>No stock here yet.</p>
    <button style="margin-top:10px" @click="openAdd()">Add your first item</button></div>

  <!-- Action sheet: styled replacement for the old prompt() dialogs -->
  <div v-if="sheetFor" class="modal-backdrop" @click.self="closeSheet">
    <div class="card modal sheet" v-trap="closeSheet" aria-label="Item actions">
      <h2 style="margin-bottom:4px">{{ sheetFor.product?.name }}</h2>
      <p class="muted" style="margin-top:0">{{ sheetFor.quantityKind==='exact' ? (sheetFor.quantity+' '+sheetFor.unit) : sheetFor.quantityText }}
        · {{ sheetFor.storageMethod.replace('_',' ') }}<span v-if="sheetFor.packageState==='opened'"> · open</span></p>
      <p v-if="sheetNutrition" class="muted" style="margin-top:-2px;font-size:.8rem;font-variant-numeric:tabular-nums">
        🍎 {{ sheetNutrition.text }} <span style="opacity:.7">{{ sheetNutrition.per }}</span>
        <template v-if="sheetPacks > 1"><br>These figures are from its first barcode. Other packs may differ.</template></p>

      <!-- Grouped with the nutrition line: both are derived facts about the food
           that carry their own provenance. Menu state only, so the correct /
           split / move forms stay single-purpose. -->
      <AllergenPanel v-if="!sheetMode && sheetAllergens !== undefined"
                     :block="sheetAllergens" :shop-pack="sheetShopPack" />
      <ProductFood v-if="sheetFor.product && (!sheetMode || sheetMode==='food')"
                   :product="sheetFor.product" :unit="sheetFor.unit" :picking="sheetMode==='food'"
                   @update:picking="sheetMode = $event ? 'food' : ''" />

      <template v-if="!sheetMode">
        <button class="opt" @click="sheetStart('correct')"><span class="em">📏</span> Correct amount</button>
        <button class="opt" @click="sheetStart('split')"><span class="em">✂️</span> Split off a portion</button>
        <button v-if="sheetFor.locationEstimated" class="opt" @click="confirmPlacement(sheetFor);closeSheet()"><span class="em">✅</span> Confirm this place is right</button>
        <button class="opt" @click="sheetStart('move')"><span class="em">📦</span> Move to another place</button>
        <button v-if="sheetFor.storageMethod!=='frozen'" class="opt" @click="freezeLot(sheetFor);closeSheet()"><span class="em">❄️</span> Freeze</button>
        <button v-else class="opt" @click="thawLot(sheetFor);closeSheet()"><span class="em">💧</span> Thaw</button>
        <button v-if="sheetFor.packageState==='sealed'" class="opt" @click="openPkg(sheetFor);closeSheet()"><span class="em">📭</span> Mark opened</button>
        <button class="opt" @click="markLow(sheetFor)"><span class="em">🛒</span> Running low — add to list</button>
        <div class="divider"></div>
        <button class="opt danger-opt" @click="sheetDelete"><span class="em">🗑️</span> Remove (no history)</button>
      </template>

      <template v-else-if="sheetMode==='move'">
        <label class="field"><span>Move to</span>
          <select v-model="sheetLoc">
            <option value="">Unassigned</option>
            <option v-for="l in locations" :key="l.id" :value="l.id">{{ l.name }}</option>
          </select></label>
        <div class="row"><button class="secondary" @click="sheetMode=''">Back</button>
          <button @click="sheetCommit">Move</button></div>
      </template>

      <template v-else-if="sheetMode!=='food'">
        <label class="field"><span>{{ sheetMode==='correct' ? 'Measured amount' : 'Amount to split off' }} ({{ sheetFor.unit }})</span>
          <input type="number" step="any" min="0" v-model="sheetVal" /></label>
        <div class="row"><button class="secondary" @click="sheetMode=''">Back</button>
          <button :disabled="sheetVal===''" @click="sheetCommit">{{ sheetMode==='correct' ? 'Correct' : 'Split' }}</button></div>
      </template>
    </div>
  </div>

  <!-- Reconcile a location: walk it, fix reality, commit as one reversible op -->
  <div v-if="reconcileFor" class="modal-backdrop" @click.self="reconcileFor=null">
    <div class="card modal" v-trap="() => reconcileFor=null" aria-label="Reconcile location">
      <h2>Reconcile — {{ reconcileFor.name }}</h2>
      <p class="muted" style="margin-top:0">Set what's actually there, mark anything missing, and add what you found. Committed as one undoable step.</p>
      <table v-if="reconcileRows.length">
        <thead><tr><th>Item</th><th>Count</th><th>Missing</th></tr></thead>
        <tbody>
          <tr v-for="r in reconcileRows" :key="r.lot.id">
            <td>{{ r.lot.product?.name }} <span class="muted">({{ r.lot.unit }})</span></td>
            <td><input type="number" step="any" min="0" v-model="r.count" :disabled="r.missing" style="width:90px" /></td>
            <td><input type="checkbox" v-model="r.missing" style="width:auto" /></td>
          </tr>
        </tbody>
      </table>
      <p v-else class="muted">Nothing tracked here yet.</p>
      <div class="divider"></div>
      <p class="muted" style="margin:0 0 6px;font-weight:600">Found something new?</p>
      <div v-for="(a,i) in reconcileAdds" :key="i" class="row" style="margin-bottom:6px">
        <input v-model="a.name" placeholder="name" />
        <input type="number" step="any" v-model="a.quantity" style="width:80px" />
        <input v-model="a.unit" style="width:80px" placeholder="unit" />
      </div>
      <button class="secondary sm" @click="addReconcileRow">＋ Add found item</button>
      <div class="row" style="margin-top:16px"><div class="grow"></div>
        <button class="secondary" @click="reconcileFor=null">Cancel</button>
        <button @click="commitReconcile">Commit reconciliation</button></div>
    </div>
  </div>

  <datalist id="dl-names"><option v-for="n in (suggest.names || [])" :key="n" :value="n" /></datalist>
  <datalist id="dl-cats"><option v-for="c in suggest.categories" :key="c" :value="c" /></datalist>
  <datalist id="dl-units"><option v-for="u in suggest.units" :key="u" :value="u" /></datalist>
  <datalist id="dl-fam"><option v-for="f in suggest.families" :key="f" :value="f" /></datalist>
  <datalist id="dl-fresh"><option v-for="f in suggest.freshness" :key="f" :value="f" /></datalist>
  <datalist id="dl-storage"><option v-for="s in suggest.storageMethods" :key="s" :value="s" /></datalist>

  <!-- Add stock -->
  <AddStockModal v-model="showAdd" :initial-name="addInitialName" can-check @added="refresh" @check="openSheet" />

  <!-- Bulk add -->
  <div v-if="showBulk" class="modal-backdrop" @click.self="showBulk = false">
    <div class="card modal" v-trap="() => showBulk = false" aria-label="Bulk add">
      <h2>⧉ Bulk add</h2>
      <p class="muted" style="margin-top:0">Many items at once — a grocery haul, a farm box, or a butchered animal. Shared settings apply to every row.</p>

      <div class="receipt">
        <label class="field"><span>✨ Paste a receipt / order — or snap a photo</span>
          <textarea v-model="receiptText" rows="3"
            :placeholder="assistantCfg.enabled ? 'Paste your grocery receipt or order confirmation…' : 'Set an LLM provider (add-on options) to auto-extract'" /></label>
        <div class="row" style="justify-content:space-between;align-items:center">
          <label class="secondary sm" :class="{ disabled: extracting || !assistantCfg.enabled }" style="cursor:pointer">📷 Photo
            <input type="file" hidden accept="image/*" capture="environment"
              :disabled="extracting || !assistantCfg.enabled" @change="extractPhoto" /></label>
          <button class="secondary sm" :disabled="extracting || !assistantCfg.enabled || !receiptText.trim()"
            @click="extractReceipt">{{ extracting ? 'Extracting…' : '✨ Extract from text' }}</button>
        </div>
      </div>
      <div class="divider"></div>

      <div class="row">
        <label class="field" style="flex:1"><span>Default storage</span>
          <input v-model="bulk.shared.storageMethod" list="dl-storage" /></label>
        <label class="field" style="flex:1"><span>Default category</span>
          <input v-model="bulk.shared.category" list="dl-cats" /></label>
      </div>
      <div class="row">
        <label class="field" style="flex:1"><span>Group</span><input v-model="bulk.shared.family" list="dl-fam" placeholder="optional" /></label>
        <label class="field" style="flex:1"><span>Source</span><input v-model="bulk.shared.source" placeholder="e.g. Costco" /></label>
        <label class="field" style="flex:1"><span>Location</span>
          <select v-model="bulk.shared.locationId"><option value="">Unassigned</option>
            <option v-for="l in locations" :key="l.id" :value="l.id">{{ l.name }}</option></select></label>
      </div>
      <div class="divider"></div>
      <div v-for="(r,i) in bulk.rows" :key="i" class="qrow">
        <div class="qrow-main">
          <input v-model="r.name" list="dl-names" placeholder="Item name" class="qrow-name" @change="classifyBulkRow(r)" />
          <span v-if="r.confidence != null" class="badge" :class="r.confidence < 0.6 ? 'expiring' : ''"
            :title="r.confidence < 0.6 ? 'low extraction confidence — check this one' : 'extraction confidence'">
            {{ Math.round(r.confidence * 100) }}%</span>
          <button type="button" class="ghost sm qrow-del" @click="bulk.rows.splice(i,1)" aria-label="Remove row">✕</button>
        </div>
        <div class="qrow-meas">
          <input type="number" v-model.number="r.quantity" placeholder="qty" class="qrow-qty" aria-label="Quantity" />
          <input v-model="r.unit" list="dl-units" placeholder="unit" class="qrow-unit" aria-label="Unit" />
          <input v-model="r.storageMethod" list="dl-storage" placeholder="(default storage)" class="qrow-store" aria-label="Storage" />
        </div>
      </div>
      <button class="secondary sm" @click="addBulkRow">＋ Another row</button>
      <details style="margin-top:8px"><summary class="muted sm">Or paste “name, qty, unit” lines</summary>
        <textarea rows="4" style="width:100%;margin-top:6px" placeholder="Ribeye, 2, pack&#10;Ground beef, 1, kg" @change="(e)=>pasteBulk(e.target.value)"></textarea>
      </details>
      <div class="row" style="justify-content:flex-end;margin-top:14px">
        <button class="secondary" @click="showBulk=false">Cancel</button>
        <button class="secondary" @click="stageForReview" title="Double-check before adding">🔎 Send to review</button>
        <button @click="submitBulk">Add all</button></div>
    </div>
  </div>

  <!-- Consume / outcome -->
  <div v-if="consumeFor" class="modal-backdrop" @click.self="consumeFor = null">
    <div class="card modal" style="max-width:420px" v-trap="() => consumeFor = null" aria-label="Use item">
      <h2>{{ consumeFor.product?.name }}</h2>
      <p class="muted" style="margin-top:0">How did it go? This teaches Edibl how long things really last for you.</p>
      <label class="field" style="width:140px"><span>Quantity</span>
        <input type="number" min="0" :max="consumeFor.quantity" v-model.number="consumeQty" /></label>
      <div class="outcome-grid">
        <button class="secondary" @click="doConsume('eaten')">🍽️ Ate it</button>
        <button class="secondary" @click="doConsume('spoiled')">🦠 Went bad</button>
        <button class="secondary" @click="doConsume('expired')">📅 Expired</button>
        <button class="secondary" @click="doConsume('discarded')">🗑️ Tossed</button>
      </div>
      <div class="divider"></div>
      <label class="field"><span>Or just update freshness</span>
        <input list="dl-fresh" placeholder="fresh / ripe / opened…" @change="(e)=>setFresh(consumeFor, e.target.value)" /></label>
      <div class="row" style="justify-content:flex-end;margin-top:10px">
        <button class="ghost" @click="consumeFor = null">Close</button></div>
    </div>
  </div>
</template>

<style scoped>
.toast { background: rgba(47,158,87,.14); border: 1px solid var(--primary, #2f9e57);
  color: var(--text, #eee); padding: 10px 14px; border-radius: 8px; margin-bottom: 12px; }
.chip { margin-left: 6px; }
.grp { cursor: pointer; }
.caret { display: inline-block; width: 1em; color: var(--muted); }
/* Nested lot rows read as children of the group above: a subtle tint + a tree rail
   (a ├ tick into each lot, └ closing the last one) instead of a loose ↳ glyph. */
.lot td { background: var(--surface-2); font-size: .9rem; }
.lot td:first-child { padding-left: 34px; position: relative; }
.lot td:first-child::before {                       /* the vertical connecting rail */
  content: ''; position: absolute; left: 17px; top: 0; bottom: 0;
  width: 2px; background: var(--border);
}
.lot.lot-last td:first-child::before { bottom: 50%; }   /* stop at the last lot's midline (└) */
.lot td:first-child::after {                        /* short branch tick into each lot */
  content: ''; position: absolute; left: 17px; top: 50%;
  width: 11px; height: 2px; background: var(--border);
}
/* ★ staple toggle — quiet by default, accent when active */
.star { background: transparent; color: var(--muted); border: none; padding: 0 4px;
  font-size: 1rem; line-height: 1; cursor: pointer; vertical-align: baseline; }
.star:hover { background: transparent; color: var(--star); }
.star.on { color: var(--star); }
/* Low-confidence auto-guessed location — stands out (warning) until confirmed. */
.loc-guess { color: var(--warning); font-weight: 600; }
.loc-guess sup { font-size: .7em; margin-left: 1px; font-weight: 700; }
.loc-ok { background: transparent; color: var(--success); border: none; padding: 0 5px;
  margin-left: 2px; cursor: pointer; font-size: .9rem; line-height: 1; }
.loc-ok:hover { background: transparent; filter: brightness(.88); }
/* freshness distribution bar under a group's on-hand count */
.freshbar { display: flex; height: 4px; margin-top: 5px; border-radius: 999px;
  overflow: hidden; background: var(--surface-2, rgba(127,127,127,.15)); max-width: 130px; }
.freshbar .fb { height: 100%; }
.freshbar .fb.fresh { background: var(--success); }
.freshbar .fb.soon { background: var(--warning); }
.freshbar .fb.bad { background: var(--danger); }
/* Mobile: drop the secondary "products / where" column so the grouped table fits
   the viewport (group name + expand still convey it) instead of clipping off-screen. */
@media (max-width: 720px) {
  table.stock-grouped { min-width: 0; }
  .stock-grouped :is(th, td):nth-child(2) { display: none; }
}
.scanbox { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; margin-bottom: 10px; }
.scanbox video { width: 100%; max-height: 200px; border-radius: 8px; background: #000; }
.outcome-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 10px; }
.outcome-grid button { width: 100%; }
.sm { font-size: .8rem; }
.receipt textarea { width: 100%; resize: vertical; }
.secondary.disabled { opacity: .5; pointer-events: none; }
.morebtn { padding: 4px 0; margin: 2px 0 6px; color: var(--muted, #999); }
.morebtn:hover { color: var(--text, #eee); }
/* Copy-paste queue row: item name gets its own full-width line so it's never
   crushed on mobile; the measure (qty/unit/storage) sits on a compact second line. */
.qrow { border: 1px solid var(--border, rgba(255,255,255,.12)); border-radius: 8px;
  padding: 8px; margin-bottom: 8px; display: flex; flex-direction: column; gap: 8px; }
.qrow-main { display: flex; align-items: center; gap: 8px; }
.qrow-name { flex: 1; min-width: 0; }
.qrow-del { flex: none; color: var(--muted, #999); }
.qrow-meas { display: flex; gap: 8px; }
.qrow-qty { width: 70px; flex: none; }
.qrow-unit { width: 90px; flex: none; }
.qrow-store { flex: 1; min-width: 0; }
</style>

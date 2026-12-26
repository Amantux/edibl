<script setup>
// Self-contained "Add stock" dialog, usable from anywhere (Stock page, Dashboard,
// omnibox). Fetches its own reference data on open, classifies + autocompletes as
// you type, defaults a repeat item to where most of its kind already lives, supports
// barcode scan, and emits `added` after each add so the host can refresh.
import { ref, computed, nextTick, watch, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { ui } from '../ui'
import { rememberedLine } from '../utils/remembered'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  initialName: { type: String, default: '' },
  canCheck: { type: Boolean, default: false },   // the parent opens an item's details on `check`
})
const emit = defineEmits(['update:modelValue', 'added', 'check'])

const locations = ref([])
const products = ref([])
const suggest = ref({ categories: [], units: [], families: [], storageMethods: [] })
const freshnessScales = ref({})
const groups = ref([])
const showMore = ref(false)
const nameInput = ref(null)
const loaded = ref(false)

function blankForm() {
  return { productName: '', brand: '', category: '', family: '', quantity: 1, unit: 'count',
    storageMethod: 'refrigerated', freshness: '', locationId: '', source: '',
    barcode: '', bestBy: '', itemType: 'food' }
}
const form = ref(blankForm())

const productMap = computed(() => {
  const m = {}
  for (const p of products.value) m[(p.name || '').trim().toLowerCase()] = p
  return m
})
// product name → the location holding most of its active lots ("with the others").
const productLocationMode = computed(() => {
  const counts = {}
  for (const g of groups.value) for (const s of (g.lots || [])) {
    const name = (s.product?.name || '').trim().toLowerCase()
    const loc = s.location?.id
    if (!name || !loc) continue
    ;(counts[name] = counts[name] || {})[loc] = (counts[name]?.[loc] || 0) + 1
  }
  const mode = {}
  for (const [name, locs] of Object.entries(counts)) {
    mode[name] = Object.entries(locs).sort((a, b) => b[1] - a[1])[0][0]
  }
  return mode
})
const _SCALE_BY_CAT = { produce: 'produce', bakery: 'bakery', meat: 'meat', seafood: 'meat' }
const conditionScale = computed(() => {
  const cat = (form.value.category || '').trim().toLowerCase()
  const s = freshnessScales.value
  return s[_SCALE_BY_CAT[cat] || 'default'] || s.default || []
})

let loading = null                      // the newest load, for whoever has to wait for it
async function loadData() {
  const [locs, prods, meta, grp, sug] = await Promise.all([
    api.get('/locations').catch(() => []),
    api.get('/products').catch(() => []),
    api.get('/meta').catch(() => ({})),
    api.get('/stock/grouped').catch(() => ({ groups: [] })),
    api.get('/products/suggestions').catch(() => ({})),
  ])
  locations.value = locs
  products.value = prods.items || prods
  freshnessScales.value = meta.freshnessScales || {}
  groups.value = grp.groups || []
  suggest.value = (sug && sug.storageMethods?.length) ? sug : {
    categories: meta.categories || [], units: meta.units || [], families: [],
    storageMethods: meta.storageMethods || [] }
  loaded.value = true
  applyProductDefaults()          // for a name typed before the list was here
}

// server-side item-name autocomplete (debounced)
const nameOptions = ref([])
// Products here whose food the household also calls what was typed.
const called = ref({ q: '', names: [] })
let nameTimer = null
function onNameInput() {
  clearTimeout(nameTimer)
  const q = (form.value.productName || '').trim()
  if (q.length < 1) { nameOptions.value = []; return }
  nameTimer = setTimeout(async () => {
    try {
      const r = await api.get('/products/autocomplete?q=' + encodeURIComponent(q))
      nameOptions.value = r.names || []
      called.value = { q, names: r.called || [] }
    }
    catch (e) { /* keep last */ }
  }, 180)
}

const alsoCalled = computed(() => (called.value.q === (form.value.productName || '').trim() ? called.value.names : []))
async function useCalled(name) {
  form.value.productName = name
  onNameChange()
  await nextTick()
  nameInput.value?.focus()
}

// A unit the app filled in may be replaced by a better guess; one a person chose may not.
let guessedUnit = 'count'
const unitIsGuess = () => !form.value.unit || form.value.unit === guessedUnit
function guessUnit(u) { if (u && unitIsGuess()) form.value.unit = guessedUnit = u }
function applyProductDefaults() {
  const key = (form.value.productName || '').trim().toLowerCase()
  const p = productMap.value[key]
  if (p) {
    if (!form.value.category) form.value.category = p.category || ''
    if (!form.value.family) form.value.family = p.family || ''
    // Counted as its pack was weighed, or that weight could not be used.
    if (p.packUnit) guessUnit(p.packUnit)
    else guessUnit(p.defaultUnit)
  }
  if (!form.value.locationId && productLocationMode.value[key]) {
    form.value.locationId = productLocationMode.value[key]
  }
}

const classifying = ref(false)
const classifyHint = ref('')
const locationHint = ref('')   // "Suggested: Freezer" — cleared when the user overrides
const suggestedLocId = ref('')  // the area WE auto-filled, so a re-classify can replace it
const autoFilled = computed(() => [locationHint.value, classifyHint.value].filter(Boolean).join(' · '))
let classifyToken = 0
async function classifyAndFill() {
  const name = (form.value.productName || '').trim()
  classifyHint.value = ''
  if (name.length < 2 || productMap.value[name.toLowerCase()]) return
  const token = ++classifyToken
  classifying.value = true
  try {
    const c = await api.post('/stock/classify', { name })
    if (token !== classifyToken || productMap.value[name.toLowerCase()]) return   // the lists know it by now
    if (!form.value.category && c.category) form.value.category = c.category
    if (!form.value.family && c.family) form.value.family = c.family
    if (guessedUnit === 'count') guessUnit(c.unit)
    if (form.value.storageMethod === 'refrigerated' && c.storageMethod) form.value.storageMethod = c.storageMethod
    form.value.itemType = c.itemType || 'food'
    // Default placement: fill when the user hasn't picked an area and history
    // (applyProductDefaults) didn't place it — and REPLACE an earlier auto-suggestion
    // when the name is re-classified. Never overrides a user/history choice; picking a
    // different area just becomes the next correction.
    const wasAuto = form.value.locationId && form.value.locationId === suggestedLocId.value
    if (c.suggestedLocation && (!form.value.locationId || wasAuto)) {
      form.value.locationId = c.suggestedLocation.locationId
      suggestedLocId.value = c.suggestedLocation.locationId
      locationHint.value = c.suggestedLocation.locationName
    } else if (wasAuto) {                       // re-classified, no suggestion → drop the stale one
      form.value.locationId = ''; suggestedLocId.value = ''; locationHint.value = ''
    }
    classifyHint.value = c.category
      ? `category ${c.category}${c.storageMethod ? ' · stored ' + c.storageMethod.replace('_', ' ') : ''}` : ''
  } catch (e) { /* silent */ } finally { if (token === classifyToken) classifying.value = false }
}
// On the way down, and not a held key: the Enter that opened this form ends up in here.
function onNameEnter(e) {
  if (e.repeat || e.isComposing) return
  applyProductDefaults()                 // `change` comes only after this
  add()
}
function onNameChange() { applyProductDefaults(); classifyAndFill() }

function close() { stopScan(); emit('update:modelValue', false) }

async function submitAdd(keepOpen) {
  if (!form.value.productName.trim()) return
  const body = { ...form.value }
  for (const k of ['bestBy', 'locationId', 'barcode', 'freshness', 'family', 'source', 'category', 'brand']) {
    if (!body[k]) delete body[k]
  }
  if (label.value.barcode === body.barcode) {
    for (const k of ['packSize', 'allergens', 'nutrition']) if (label.value[k]) body[k] = label.value[k]
  }
  let said
  const mine = form.value
  try {
    said = await api.post('/stock', body)
  } catch (e) { ui.error(e.message || 'Could not add the item.'); return }
  emit('added')
  if (!props.modelValue || form.value !== mine) {       // cancelled too late; another form may be open
    ui.info(`${body.productName.trim()} was already added.`)
    return
  }
  classifyHint.value = locationHint.value = ''
  const line = rememberedLine(said?.remembered, body.productName.trim(), props.canCheck && !keepOpen)
  if (line) ui.dismiss(notice)          // one at a time, the newest
  if (keepOpen) {
    Object.assign(form.value, { productName: '', quantity: 1, barcode: '',
      bestBy: '', freshness: '', itemType: 'food' })
    scanned.value = { code: '', says: '' }
    if (form.value.unit === 'count') guessedUnit = 'count'        // a choice for the item before
    if (line) notice = ui.info(line, { timeout: 12000 })
    else ui.success('Added — keep going.')
    api.get('/products').then((p) => { products.value = p.items || p })  // learn the new product
    await nextTick(); nameInput.value?.focus()
  } else {
    if (line) {
      notice = ui.info(line, { timeout: 12000, ...(props.canCheck && { action: { label: 'Check', run: () => emit('check', said) } }) })
    }
    close()
  }
}
let notice                              // its button works on this page only
onBeforeUnmount(() => ui.dismiss(notice))
const adding = ref('')                  // the button that is at work: two quick taps would add it twice
async function once(keepOpen) {
  if (adding.value || !form.value.productName.trim()) return
  const asked = form.value
  adding.value = keepOpen ? 'another' : 'add'
  try {
    await loading                       // they say what a known item is counted in
    if (!props.modelValue || form.value !== asked) return       // cancelled meanwhile
    applyProductDefaults()
    await submitAdd(keepOpen)
  } finally { if (form.value === asked) adding.value = '' }
}
const add = () => once(false)
const addAnother = () => once(true)

// barcode
const scanning = ref(false)
const scanVideo = ref(null)
let scanStream = null
let zxingReader = null
let zxingControls = null
const label = ref({ barcode: '' })     // { packSize, allergens, nutrition }: what the label of a scanned pack says
const scanned = ref({ code: '', says: '' })          // the last code looked up, once each
const scanLine = ref(null)
// Again when the lists arrive: they add a field above it.
watch([() => scanned.value.says, loaded], ([says]) => { if (says) scanLine.value?.scrollIntoView({ block: 'nearest' }) }, { flush: 'post' })
async function lookupBarcode() {
  const code = (form.value.barcode || '').trim()
  if (!code || code === scanned.value.code) return
  scanned.value = { code, says: 'Looking it up…' }
  // The code was changed, or the item added, while this was in flight.
  const late = () => scanned.value.code !== code || (form.value.barcode || '').trim() !== code
  try {
    const res = await api.get('/products/barcode/' + encodeURIComponent(code))
    if (late()) return
    const hit = res.found ? res.product : res.suggestion
    label.value = { ...(res.label || res.suggestion), barcode: code }
    if (hit) {
      form.value.productName = form.value.productName || hit.name || ''
      if (hit.brand) form.value.brand = hit.brand
      // Only trust a confident category; "other" (the web-search fallback default)
      // must not block classification below — that's what caused scanned cans to
      // land as other + refrigerated + a ~10-day expiry.
      if (hit.category && hit.category !== 'other') form.value.category = hit.category
      if (hit.family) form.value.family = hit.family
      applyProductDefaults()
      guessUnit(res.found ? hit.packUnit : res.remembered?.pack?.unit)
      // Classify so a scanned item gets a real category / storage / unit (and a
      // sane estimated expiry) instead of the blank-form defaults.
      await classifyAndFill()
      if (late()) return
      // Surface confidence: a web-search guess is weaker than a product-DB / OFF hit.
      scanned.value.says = (res.found ? `Known: ${hit.name}`
        : hit.source === 'remembered' ? `Remembered: ${hit.name}. Check that it’s the same.`
        : hit.source === 'websearch' ? `Web guess “${hit.name}” — please verify.`
          : `Found “${hit.name}” — check details.`)
    } else scanned.value.says = res.shopMade ? 'This looks like a shop’s own barcode, so Edibl can’t look it up. Type the name yourself.'
      : 'Barcode not recognized — fill it in and it’ll be remembered.'
  } catch (e) { if (!late()) scanned.value = { code: '', says: '' } }     // offline: ask again next time
}
// Scanning works wherever the browser can open the camera. Chromium uses the
// native BarcodeDetector; Safari and Firefox — including iOS, which has no
// BarcodeDetector at all — fall back to a bundled ZXing decoder, so iPhones scan too.
const canScan = typeof navigator !== 'undefined' && !!navigator.mediaDevices?.getUserMedia
// 1D product symbologies vs 2D. Only 1D codes are looked up as product barcodes; a
// 2D QR is understood as "not a product code" rather than fed to the barcode lookup.
const ONE_D = ['ean_13', 'ean_8', 'upc_a', 'upc_e', 'code_128', 'code_39', 'code_93', 'codabar', 'itf']
const SCAN_FORMATS = [...ONE_D, 'qr_code', 'data_matrix', 'aztec', 'pdf417']

// A detected code, already classified by its engine. Only 1D product barcodes
// drive the lookup; a 2D QR is flagged instead of being looked up as a UPC.
async function onScanned(rawValue, is1D) {
  stopScan()
  if (is1D) { form.value.barcode = rawValue; await lookupBarcode() }
  else ui.info('That looks like a QR/2D code, not a product barcode — type the item name.')
}

async function startNativeScan() {
  if (scanVideo.value) { scanVideo.value.srcObject = scanStream; await scanVideo.value.play() }
  let formats = SCAN_FORMATS
  try {
    const supported = await window.BarcodeDetector.getSupportedFormats()
    formats = SCAN_FORMATS.filter((f) => supported.includes(f))
  } catch (e) { /* fall back to detector defaults */ }
  const detector = new window.BarcodeDetector(formats.length ? { formats } : undefined)
  const tick = async () => {
    if (!scanning.value) return
    try {
      const codes = await detector.detect(scanVideo.value)
      if (codes && codes.length) { await onScanned(codes[0].rawValue, ONE_D.includes(codes[0].format)); return }
    } catch (e) { /* frame not ready */ }
    requestAnimationFrame(tick)
  }
  requestAnimationFrame(tick)
}

async function startZxingScan() {
  // ZXing reuses the stream we already opened (attaches it to the preview element),
  // so there's only ever one camera session. Classify by the real symbology it
  // reports (2D = QR/DataMatrix/Aztec/PDF417/MaxiCode), not by guessing.
  const { BrowserMultiFormatReader, BarcodeFormat } = await import('@zxing/browser')
  const TWO_D = new Set([BarcodeFormat.QR_CODE, BarcodeFormat.DATA_MATRIX,
    BarcodeFormat.AZTEC, BarcodeFormat.PDF_417, BarcodeFormat.MAXICODE,
    BarcodeFormat.MICRO_QR_CODE])
  zxingReader = new BrowserMultiFormatReader()
  let handled = false
  zxingControls = await zxingReader.decodeFromStream(
    scanStream, scanVideo.value,
    (result, _err, controls) => {
      if (!result || handled) return
      handled = true
      // Stop via the controls handed to the callback: the very first frame can fire
      // synchronously, before the awaited promise assigns zxingControls, so relying
      // on the outer handle would leave the decode loop running.
      try { controls.stop() } catch (e) { /* noop */ }
      onScanned(result.getText(), !TWO_D.has(result.getBarcodeFormat()))
    },
  )
}

async function startScan() {
  if (!canScan) { ui.info('Camera scan unsupported here — type the number.'); return }
  scanning.value = true
  try {
    scanStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } })
    await new Promise((r) => setTimeout(r, 50))
    if ('BarcodeDetector' in window) await startNativeScan()
    else await startZxingScan()
  } catch (e) { stopScan(); ui.error('Camera error: ' + (e.message || e.name)) }
}

function stopScan() {
  scanning.value = false
  try { zxingControls?.stop() } catch (e) { /* noop */ }
  zxingControls = null
  if (scanStream) { scanStream.getTracks().forEach((t) => t.stop()); scanStream = null }
}
// Release the camera if the view is torn down while scanning (route change / phone
// Back button) — those paths never run close(), so without this the camera leaks.
onBeforeUnmount(stopScan)

// Open behaviour: (re)load data, reset the form, prefill + classify a supplied name.
watch(() => props.modelValue, async (v) => {
  if (!v) return
  showMore.value = false
  form.value = blankForm()
  adding.value = ''
  guessedUnit = 'count'
  scanned.value = { code: '', says: '' }
  classifyHint.value = locationHint.value = suggestedLocId.value = ''
  await nextTick(); nameInput.value?.focus()     // before the lists: later it would take the cursor away
  form.value.productName = props.initialName || ''       // now, or it would replace what is typed meanwhile
  loading = loadData()
  if (!loaded.value) await loading       // first open awaits; later refresh in bg
  if (props.initialName && form.value.productName === props.initialName) { onNameChange(); onNameInput() }
}, { immediate: true })
</script>

<template>
  <div v-if="modelValue" class="modal-backdrop" @click.self="close">
    <div class="card modal addstock" v-trap="close" aria-label="Add stock">
      <h2>Add stock</h2>
      <label class="field" style="margin-bottom:6px"><span>What is it?</span>
        <input ref="nameInput" v-model="form.productName" list="dl-add-names" placeholder="e.g. Organic milk"
          @input="onNameInput" @change="onNameChange" @keydown.enter="onNameEnter" /></label>
      <!-- One line, there from the start: a line that comes later moves the buttons. -->
      <p class="muted hint">
        <span v-if="alsoCalled.length" class="have">You have this as {{ alsoCalled.join(' or ') }}. See below.</span>
        <span v-else-if="classifying">✨ Filling in details…</span>
        <span v-else-if="autoFilled">✨ Filled in: {{ autoFilled }}</span></p>
      <div class="row">
        <label class="field" style="width:110px"><span>Quantity</span>
          <input type="number" min="0" v-model.number="form.quantity" @keyup.enter="add" /></label>
        <label class="field" style="width:120px"><span>Unit</span>
          <input v-model="form.unit" list="dl-add-units" /></label>
        <label class="field" style="flex:1"><span>Location</span>
          <select v-model="form.locationId" @change="locationHint = ''; suggestedLocId = ''"><option value="">Unassigned</option>
            <option v-for="l in locations" :key="l.id" :value="l.id">{{ l.name }}</option></select></label>
      </div>
      <label class="field" v-if="conditionScale.length || !loaded"><span>Condition (optional)</span>
        <select v-model="form.freshness">
          <option value="">Not tracked</option>
          <option v-for="f in conditionScale" :key="f.key" :value="f.key">{{ f.level }} · {{ f.label }}</option>
        </select></label>

      <button type="button" class="ghost sm morebtn" @click="showMore = !showMore">
        {{ showMore ? '▾ Fewer options' : '▸ More options — category, storage, expiry, barcode…' }}</button>

      <template v-if="showMore">
        <div class="row">
          <label class="field" style="flex:1"><span>Brand</span>
            <input v-model="form.brand" placeholder="optional — kept from a scan" /></label>
          <label class="field" style="flex:1"><span>Category</span>
            <input v-model="form.category" list="dl-add-cats" placeholder="e.g. dairy" /></label>
          <label class="field" style="flex:1"><span>Group (shows together, e.g. Milk)</span>
            <input v-model="form.family" list="dl-add-fam" placeholder="optional" /></label>
        </div>
        <div class="row">
          <label class="field" style="flex:1"><span>Storage</span>
            <input v-model="form.storageMethod" list="dl-add-storage" /></label>
        </div>
        <div class="row">
          <label class="field" style="flex:1"><span>Source (where from)</span>
            <input v-model="form.source" placeholder="e.g. Costco, farm share" /></label>
          <label class="field" style="flex:1"><span>Best-by date (blank = estimate)</span>
            <input type="date" v-model="form.bestBy" /></label>
        </div>
        <div class="row">
          <label class="field" style="flex:1"><span>Barcode</span>
            <input v-model="form.barcode" placeholder="scan or type" @keyup.enter="lookupBarcode" @blur="lookupBarcode" /></label>
          <button type="button" class="secondary" style="align-self:flex-end;height:38px" @click="startScan">📷 Scan</button>
        </div>
        <p ref="scanLine" class="muted" role="status" style="margin:4px 0 0;min-height:3em">{{ scanned.code === form.barcode.trim() ? scanned.says : '' }}</p>
        <div v-if="scanning" class="scanbox"><video ref="scanVideo" muted playsinline></video>
          <button type="button" class="ghost sm" @click="stopScan">Stop</button></div>
      </template>

      <p class="muted" style="font-size:.8rem;margin-top:4px">Leave expiry blank — Edibl estimates it and learns from your history.</p>
      <div class="row actions" style="justify-content:flex-end;margin-top:6px;gap:8px">
        <button class="secondary" @click="close">Cancel</button>
        <button class="secondary" :disabled="!form.productName.trim()" :class="{ wait: adding }" :aria-busy="adding === 'another'" @click="addAnother">{{ adding === 'another' ? 'Adding…' : 'Add & another' }}</button>
        <button :disabled="!form.productName.trim()" :class="{ wait: adding }" class="addbtn" :aria-busy="adding === 'add'" @click="add">{{ adding === 'add' ? 'Adding…' : 'Add' }}</button></div>
      <!-- Last, and the form hangs from the top: it comes while typing and must not move a button. -->
      <div role="status"><p v-if="alsoCalled.length" class="called">“{{ called.q }}” is another name for something you already have.
        <button v-for="n in alsoCalled" :key="n" type="button" class="secondary" @click="useCalled(n)">Use {{ n }}</button></p></div>

      <datalist id="dl-add-names"><option v-for="n in nameOptions" :key="n" :value="n" /></datalist>
      <datalist id="dl-add-cats"><option v-for="c in suggest.categories" :key="c" :value="c" /></datalist>
      <datalist id="dl-add-units"><option v-for="u in suggest.units" :key="u" :value="u" /></datalist>
      <datalist id="dl-add-fam"><option v-for="f in suggest.families" :key="f" :value="f" /></datalist>
      <datalist id="dl-add-storage"><option v-for="s in suggest.storageMethods" :key="s" :value="s" /></datalist>
    </div>
  </div>
</template>

<style scoped>
.addstock { align-self: start; }
@media (min-width: 721px) { .addstock { margin-top: 4vh; } }
.have { font-weight: 600; color: var(--text); }
.called { margin: 16px 0 0; font-size: .9rem; }
.called button { display: block; min-height: 44px; margin-top: 8px; max-width: 100%; white-space: normal; overflow-wrap: anywhere; }
.morebtn { padding-left: 0; }
.actions button { padding-inline: 10px; }
.addbtn { min-width: 92px; }            /* "Adding…" fits, so nothing moves */
.wait { opacity: .6; }
.hint { height: 1.5em; margin: 0 0 12px; font-size: .75rem; line-height: 1.5; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.scanbox { margin-top: 10px; }
.scanbox video { width: 100%; border-radius: var(--radius-sm); background: #000; max-height: 240px; }
</style>

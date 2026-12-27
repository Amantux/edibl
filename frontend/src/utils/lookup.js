// What a lookup found (POST /products/lookup, docs/food-lookup.md), as rows for a form.
// Every row is an estimate that a person takes one by one; nothing here chooses.
import { asWeight, exact, oneOf, volumeName, volumeOf } from './measure'

/** Only a web address becomes a link. */
export const webLink = (url) => (/^https?:\/\/[^\s/]/i.test(url || '') ? url : null)
export const host = (url) => { try { return new URL(url).hostname.replace(/^www\./, '') } catch { return '' } }

/** The answer with each row's sources in place of their ids. */
export function resolved(answer) {
  const by = Object.fromEntries(answer.sources.map((s) => [s.id, s]))
  const put = (row) => ({ ...row, sources: row.sources.map((i) => by[i]).filter(Boolean) })
  return { measures: answer.measures.map(put), weights: answer.weights.map(put),
    description: answer.description ? put(answer.description) : null, written: answer.writtenDescription?.text || '', foods: answer.foods, status: answer.status }
}

const sameRow = (a, b) => ['amount', 'unit', 'per', 'item', 'kind', 'grams'].every((k) => a[k] === b[k])
/** A photo or a web search is paid for, so what it found stays when the next lookup did
 *  not ask that source again, or could not. The packet's stays when it was not asked. */
export function merge(old, next) {
  if (!old) return next
  const kept = ['photo', 'web'].filter((k) => !['ok', 'partial', 'empty'].includes(next.status[k].status))
  if (next.status.packet.reason === 'not_asked') kept.push('packet')
  const add = (a, b) => [...a, ...b.filter((o) => kept.includes(o.sources[0]?.kind) && !a.some((r) => sameRow(r, o)))]
  const status = { ...next.status }
  for (const k of ['packet', 'photo', 'web', 'description']) if (status[k]?.reason === 'not_asked') status[k] = old.status[k]
  return { measures: add(next.measures, old.measures), weights: add(next.weights, old.weights),
    description: next.description || (kept.includes('packet') ? old.description : null),
    written: next.written || old.written, foods: next.foods, status }
}

const IE = ['cookies', 'brownies', 'pies', 'smoothies', 'pierogies']
/** "cookies" -> "cookie", for the name in the form; the person can change it. */
export function itemName(word, common = []) {
  const w = String(word || '').trim().toLowerCase()
  const last = w.split(' ').pop()
  const one = IE.includes(last) || !/s$/.test(w) || /(ss|us)$/.test(w) ? (IE.includes(last) ? w.slice(0, -1) : w)
    : /ies$/.test(last) && last.length > 4 ? `${w.slice(0, -3)}y`
      : /(leaves|loaves|halves)$/.test(w) ? `${w.slice(0, -3)}f`
        : /(ch|sh|x|ss|to)es$/.test(w) ? w.slice(0, -2) : w.slice(0, -1)
  return common.find((c) => c === one) || one
}

/** Whether a kind of food says no more than the name does: "Peanut butters" for "Sunita peanut butter". */
export function repeats(says, name) {
  const words = (s) => String(s || '').toLowerCase().split(/[^\p{L}]+/u).filter(Boolean).map((w) => itemName(w))
  const known = words(name)
  return words(says).every((w) => known.includes(w))
}

/** 0.25 cup -> { amount: '1/4', unit: 'cup' }: the form's own choice when there is one. */
export function asMeasure({ amount, unit }, options) {
  const [n, u] = unit === 'l' ? [amount * 1000, 'ml'] : [amount, unit]
  const one = volumeOf('1', u, options)
  const v = options.volumes.find((o) => o.unit === u && one.ml && Math.abs(o.ml / one.ml - n) < 0.004)
  return { amount: v ? v.amount : String(Number(n.toFixed(4))), unit: u }
}

/** What to store with an accepted number. The quote is from the first source. */
export const foundOf = (row) => ({ title: row.sources[0]?.title || '', url: webLink(row.sources[0]?.url),
  quote: row.quote || '', caution: row.caution || [] })
export const sameFound = (a, b) => !!a && !!b && a.title === b.title && (a.url || null) === (b.url || null)

const far = (rows, size) => Math.max(...rows.map(size)) > 1.15 * Math.min(...rows.map(size))

/**
 * Rows by what they weigh, so that two answers about one thing stand side by side:
 * [{ kind: 'description'|'measure'|'item'|'pack', title, differ, rows: [{ ..., id, says, also, found }] }]
 */
export function groups(result, options) {
  const cup = options.volumes.find((v) => v.unit === 'cup' && v.amount === '1')
  const out = []
  const put = (kind, key, title, row) => {
    let g = out.find((o) => o.key === key)
    if (!g) out.push(g = { kind, key, title, rows: [] })
    g.rows.push({ ...row, kind, id: `${key}-${g.rows.length}`, found: foundOf(row) })
  }
  // One of the server's own plain kinds of food (KINDS in food_lookup.py), never a page's text.
  if (result.description) put('description', 'description', 'Kind of food', { ...result.description, says: result.description.text, also: '' })
  for (const m of result.measures) {
    const { amount, unit } = asMeasure(m, options)
    put('measure', 'measure', 'A cup or spoonful', { ...m, amount, unit,
      says: `${volumeName(amount, unit, options)}: ${exact(m.grams)} g`,
      also: cup && !(unit === 'cup' && amount === '1') ? `That is about ${Math.round(m.gramsPerMl * cup.ml)} g a cup` : '' })
  }
  for (const w of result.weights) {
    const d = w.division
    if (w.per === 'item') {
      const item = itemName(w.item, options.items)
      put('item', `item-${item}`, oneOf(item), { ...w, item, says: `${oneOf(item)}: ${exact(w.grams)} g`,
        also: d ? `${exact(d.grams)} g ÷ ${exact(d.count)} = ${exact(w.grams)} g each` : '' })
    } else {
      const drained = w.kind === 'drained'
      put('pack', `pack-${w.kind}`, drained ? 'A pack, drained' : 'A whole pack', { ...w, pack: drained ? 'drained' : 'net',
        says: `${drained ? 'Drained' : 'Net'} weight: ${exact(w.grams)} g`, also: '' })
    }
  }
  return out.map((g) => {
    const differ = far(g.rows, (r) => (g.kind === 'measure' ? r.gramsPerMl : r.grams))
    if (!differ) return { ...g, differ }
    // The server only compares what one lookup found; these can be from two.
    const caution = (r) => [...new Set([...r.found.caution, 'sources disagree'])]
    return { ...g, differ, rows: g.rows.map((r) => ({ ...r, found: { ...r.found, caution: caution(r) } })) }
  })
}

/** How a lookup ended, in one line. `rows`: the weights this form can take; `described`: and
 *  a description; `state`: useFoodLookup's. */
export function ending(state, rows, searched, described) {
  if (state.problem) return state.problem
  if (!state.result) return ''
  if (rows) return `${rows} ${rows === 1 ? 'weight' : 'weights'}${described ? ' and a description' : ''} found.`
  return `${described ? 'A description found. ' : ''}No weight found for this form${searched ? '' : ' yet'}.`
}

const NAMES = { packet: 'Packet', photo: 'Label photo', foodcore: 'List of foods', web: 'Web' }
/** Why a source has nothing to show. One that was not asked has its own button. */
export const notes = (status) => Object.keys(NAMES)
  .filter((k) => status[k]?.message && status[k].reason !== 'not_asked')
  .map((k) => ({ kind: k, name: NAMES[k], text: status[k].message }))

/** An accepted item weight among the rows of the form: a new one, or in place of the
 *  one there. */
export function withItem(rows, row, common) {
  const next = { item: row.item, weight: String(row.grams), weightUnit: 'g', source: 'found', found: row.found }
  const filled = rows.filter((r) => r.item || r.weight)
  const at = filled.findIndex((r) => itemName(r.item, common) === row.item)
  return at < 0 ? [...filled, next] : filled.map((r, i) => (i === at ? next : r))
}

/** What the form has for that item now: { used: is it this very number?, says }. */
export function itemNow(rows, row, common) {
  const r = rows.find((i) => itemName(i.item, common) === row.item && asWeight(i.weight))
  return { used: r?.source === 'found' && Number(r.weight) === row.grams && sameFound(r.found, row.found),
    says: r ? `${exact(asWeight(r.weight))} ${r.weightUnit}` : '' }
}

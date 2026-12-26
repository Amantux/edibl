// Putting "1 cup weighs 250 g" into words. Every size and figure comes from the
// server (GET /own-foods/measures); none is written here.

/** 16.4 -> "16", 7.81 -> "7.8", 0.53 -> "0.53". Enough to spot a slip. */
export function round(n) {
  return n.toLocaleString('en', { maximumFractionDigits: n >= 10 ? 0 : n >= 1 ? 1 : 2 })
}
export const exact = (n) => n.toLocaleString('en', { maximumFractionDigits: 3 })

const amountOf = (text) => { const [a, b = 1] = String(text).split('/').map(Number); return a / b }
/** A measure with its size. One that is not among the choices ("2 tbsp") is worked out
 *  from those that are; `ml` is null for a unit nobody knows. */
export function volumeOf(amount, unit, options) {
  const one = options.volumes.find((o) => o.unit === unit && o.amount === '1')
  return options.volumes.find((o) => o.amount === String(amount) && o.unit === unit)
    || { label: `${amount} ${unit}`, amount: String(amount), unit, ml: one ? amountOf(amount) * one.ml : null }
}

/** "1 cup", "⅓ cup", "1 ml": how a measure is said. */
export function volumeName(amount, unit, options) {
  const v = options.volumes.find((o) => o.amount === String(amount) && o.unit === unit)
  if (!v) return `${amount} ${unit}`
  return /^\d+$/.test(v.amount) ? `${v.amount} ${v.label}` : v.label
}

/** A blank or impossible weight is null: nothing to say about it yet. Plain digits only,
 *  like the server: Number() would also take "1e3". */
export function asWeight(text) {
  const plain = String(text ?? '').trim().replace(',', '.')
  return /^(\d+\.?\d*|\.\d+)$/.test(plain) && Number(plain) > 0 ? Number(plain) : null
}

/**
 * "1 cup = 250 g, so 1 tablespoon is about 16 g." The second half is there because
 * people know what a spoonful weighs better than they know a density.
 */
export function summary({ volume, weight, weightUnit, similar, estimate }, options) {
  const n = asWeight(weight)
  if (!volume || n === null) return ''
  const other = options.volumes.find((v) => v.unit === (volume.unit === 'cup' ? 'tbsp' : 'cup') && v.amount === '1')
  const name = volumeName(volume.amount, volume.unit, options)
  const first = similar || estimate
    ? `${name} is about ${exact(n)} ${weightUnit}${similar ? `, like ${similar.toLowerCase()}` : ''}`
    : `${name} = ${exact(n)} ${weightUnit}`
  return `${first}, so 1 ${other.label} is about ${round((n * other.ml) / volume.ml)} ${weightUnit}.`
}

function density(n, unit, volume) { return (n * unit.grams) / volume.ml }

/** What was probably meant by a weight no food has: the other unit, or a digit less
 *  or more. { weight, unit, text } or null. */
export function slip({ volume, weight, weightUnit }, options) {
  const n = asWeight(weight)
  const [least, most] = options.plausible
  const fits = (m, w) => density(m, w, volume) >= least && density(m, w, volume) <= most
  const found = [
    ...options.weights.filter((w) => w.unit !== weightUnit).map((w) => [n, w]),
    ...[10, 100, 1000].flatMap((f) => [n / f, n * f])
      .map((m) => [m, options.weights.find((w) => w.unit === weightUnit)]),
  ].find(([m, w]) => fits(m, w))
  return found ? { weight: found[0], unit: found[1].unit, text: `${exact(found[0])} ${found[1].unit}` } : null
}

/** "1 clove"; a food that is simply counted is "One". */
export const oneOf = (item) => (['whole one', 'count'].includes(item) ? 'One' : `1 ${String(item).trim()}`)

const WHY = { person: '', found: '' }        // a found one has its page shown below it
/** "1 clove weighs 5 g", or '' while the name or the weight is missing. */
export function itemLine({ item, weight, weightUnit, source }) {
  const n = asWeight(weight)
  return String(item || '').trim() && n !== null
    ? `${oneOf(item)} ${source === 'person' ? 'weighs' : 'is about'} ${exact(n)} ${weightUnit}${WHY[source] ?? ' (usual weight)'}` : ''
}

/** "1 tin holds 400 g, 240 g drained", or ''. A looked-up weight is "about". */
export function packLine(pack) {
  if (!pack?.unit || (!pack.net && !pack.drained)) return ''
  const w = (k) => `${pack.unsure || pack.found?.[k] ? 'about ' : ''}${exact(pack[k])} ${pack.weightUnit}`
  return `${oneOf(pack.unit)} holds ${pack.net ? w('net') : ''}${pack.net && pack.drained ? ', ' : ''}${pack.drained ? `${w('drained')} drained` : ''}`
}

/** Another weight unit. An estimate is a figure in ONE unit: 3 g must not become 3 oz,
 *  nor somebody's own weight, so it goes blank and can be taken from the offer again. */
export function withUnit(row, unit) {
  if (unit === row.weightUnit) return row
  return { ...row, weightUnit: unit, ...(row.source === 'person' ? {} : { weight: '', source: 'person' }) }
}

/** Stored item weights as rows to edit. */
export const rowsFrom = (items) => (items || []).map((i) => ({ ...i, weight: String(i.weight) }))

/** Why these rows can't be saved yet, or ''. */
export function rowProblem(rows) {
  const bad = rows.find((r) => (r.item.trim() || r.weight.trim()) && !itemLine(r))
  if (!bad) return ''
  if (!bad.item.trim()) return 'Say what weighs that, like a clove.'
  return bad.weight.trim() ? 'The weight has to be a number above zero.' : `How much does ${oneOf(bad.item)} weigh? Fill it in, or remove it.`
}

/** What to send: only what is different, so nobody else's item is touched. */
export function itemChanges(before, rows) {
  const kept = rows.filter((r) => itemLine(r))
  const same = (a, b) => a.item === b.item && Number(a.weight) === asWeight(b.weight)
    && a.weightUnit === b.weightUnit && a.source === b.source && (a.source !== 'found' || a.found?.url === b.found?.url)
  return [
    ...(before || []).filter((b) => !kept.some((r) => r.item === b.item)).map((b) => ({ item: b.item, weight: null })),
    ...kept.filter((r) => !(before || []).some((b) => same(b, r)))
      .map((r) => ({ item: r.item, weight: String(asWeight(r.weight)), weightUnit: r.weightUnit, source: r.source,
        ...(r.source === 'found' ? { found: r.found } : {}) })),
  ]
}

/** What to send when a food is edited: only what is different, so an old tab cannot undo
 *  another device's change. A cup weight taken out is `[]`. */
export function foodChanges(food, body) {
  const old = food.measures?.find((m) => m.kind === 'volume')
  const now = body.measures[0]
  const same = !old === !now && (!old || (['amount', 'unit', 'weightUnit', 'source'].every((k) => String(old[k]) === String(now[k]))
    && Number(old.weight) === Number(now.weight) && (old.similarTo || '') === (now.similarTo || '')
    && old.found?.title === now.found?.title && (old.found?.url || null) === (now.found?.url || null)))
  const { measures, name, description, ...rest } = body
  return { ...rest, ...(name.trim() === food.name ? {} : { name }),
    ...(description.trim() === (food.description || '') ? {} : { description }), ...(same ? {} : { measures }) }
}

/** For the message after cooking: which amounts leaned on an estimated weight. */
export function aboutLine(rows) {
  const names = rows.filter((r) => r.consumed > 0 && r.estimated).map((r) => r.name)
  return names.length ? `Amounts are only about right for: ${names.join(', ')} (they use an estimated weight).` : ''
}

/** Says so when a weight is one no food has, or ''. It never stops anyone saving. */
export function warning({ volume, weight, weightUnit }, options) {
  const n = asWeight(weight)
  const unit = options.weights.find((w) => w.unit === weightUnit)
  if (!volume || n === null || !unit) return ''
  const [least, most] = options.plausible
  const d = density(n, unit, volume)
  if (d >= least && d <= most) return ''
  const meant = slip({ volume, weight, weightUnit }, options)
  return `${exact(n)} ${weightUnit} is very ${d > most ? 'heavy' : 'light'} for ${volumeName(volume.amount, volume.unit, options)}. ${
    meant ? `Did you mean ${meant.text}?` : 'Check it before you save.'}`
}

// Putting "1 cup weighs 250 g" into words. Every size and figure comes from the
// server (GET /own-foods/measures); none is written here.

/** 16.4 -> "16", 7.81 -> "7.8", 0.53 -> "0.53". Enough to spot a slip. */
export function round(n) {
  return n.toLocaleString('en', { maximumFractionDigits: n >= 10 ? 0 : n >= 1 ? 1 : 2 })
}
const exact = (n) => n.toLocaleString('en', { maximumFractionDigits: 3 })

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

/** For the message after cooking: which amounts leaned on a copied weight. */
export function aboutLine(rows) {
  const names = rows.filter((r) => r.consumed > 0 && r.estimated).map((r) => r.name)
  return names.length ? `Amounts are only about right for: ${names.join(', ')} (weight copied from a similar food).` : ''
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

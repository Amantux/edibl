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

/** A blank or impossible weight is null: nothing to say about it yet. */
export function asWeight(text) {
  const n = Number(String(text ?? '').trim().replace(',', '.'))
  return String(text ?? '').trim() && Number.isFinite(n) && n > 0 ? n : null
}

/**
 * "1 cup = 250 g, so 1 tablespoon is about 16 g." The second half is there because
 * people know what a spoonful weighs better than they know a density.
 */
export function summary({ volume, weight, weightUnit, similar }, options) {
  const n = asWeight(weight)
  if (!volume || n === null) return ''
  const other = options.volumes.find((v) => v.unit === (volume.unit === 'cup' ? 'tbsp' : 'cup') && v.amount === '1')
  const name = volumeName(volume.amount, volume.unit, options)
  const first = similar ? `${name} is about ${exact(n)} ${weightUnit}, like ${similar.toLowerCase()}`
    : `${name} = ${exact(n)} ${weightUnit}`
  return `${first}, so 1 ${other.label} is about ${round((n * other.ml) / volume.ml)} ${weightUnit}.`
}

/**
 * What is probably wrong with a weight no food has, or ''. The other unit is tried
 * first, then a slipped digit.
 */
export function warning({ volume, weight, weightUnit }, options) {
  const n = asWeight(weight)
  const unit = options.weights.find((w) => w.unit === weightUnit)
  if (!volume || n === null || !unit) return ''
  const [least, most] = options.plausible
  const fits = (amount, w) => {
    const density = (amount * w.grams) / volume.ml
    return density >= least && density <= most
  }
  if (fits(n, unit)) return ''
  const swapped = options.weights.find((w) => w !== unit && fits(n, w))
  const slip = [10, 100, 1000].flatMap((f) => [n / f, n * f]).find((m) => fits(m, unit))
  const guess = swapped ? `${exact(n)} ${swapped.unit}` : slip ? exact(slip) : ''
  const said = `That is ${exact(n)} ${weightUnit} for ${volumeName(volume.amount, volume.unit, options)}.`
  return guess ? `${said} Did you mean ${guess}?` : `${said} Few foods are that ${n * unit.grams > volume.ml ? 'heavy' : 'light'}. Check it before you save.`
}

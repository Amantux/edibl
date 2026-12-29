// USDA writes a food as "Cheese, cheddar, sharp, sliced": the plain name first,
// then what kind. Splitting it into a bold part and a quiet part makes a list of
// them scannable without rewording anything: main + ' ' + rest is the exact name.
const NAME_PARTS = 2

/** @returns {{main: string, rest: string}} `rest` is '' for a short name. */
export function foodLabel(name) {
  const text = (name || '').trim()
  let depth = 0
  let commas = 0
  for (let i = 0; i < text.length; i++) {
    if (text[i] === '(') depth++
    else if (text[i] === ')') depth = Math.max(0, depth - 1)
    else if (text[i] === ',' && depth === 0 && ++commas === NAME_PARTS) {
      return { main: text.slice(0, i + 1), rest: text.slice(i + 1).trim() }
    }
  }
  return { main: text, rest: '' }
}

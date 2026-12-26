// What a scanned barcode brought back, in words. The server sends it with the item just added.
import { packLine } from './measure'

export function rememberedLine(r, name, canCheck = false) {
  if (!r) return ''
  const found = []
  if (r.food) found.push(`food ${r.food}`)
  if (r.noneFit) found.push('none of the listed foods fit')
  if (r.packIs === 'remembered') found.push(packLine(r.pack))
  const lines = [`Added ${name}.`]
  if (found.length) lines.push(`Remembered from this barcode: ${found.join('; ')}.`)
  if (r.packIs === 'otherSize') lines.push(`The label gives another size now, so the old weight isn’t used: ${packLine(r.pack)}.`)
  if (r.packIs === 'otherBarcode') lines.push(`It uses the weight from its other barcode: ${packLine(r.pack)}.`)
  const ask = r.packIs === 'otherSize' ? 'To weigh this pack' : r.packIs === 'otherBarcode' ? 'Same size?' : r.packIs ? 'Different size?' : 'Not right?'
  const how = canCheck ? 'tap Check' : 'open the item’s details'
  lines.push(ask.endsWith('?') ? `${ask} ${how[0].toUpperCase()}${how.slice(1)}.` : `${ask}, ${how}.`)
  return lines.join('\n')
}

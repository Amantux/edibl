// What a scanned barcode brought back, in words. The server sends it with the item just added.
import { packLine } from './measure'

export function rememberedLine(r, name) {
  if (!r) return ''
  const parts = []
  const pack = r.packIs === 'remembered' ? packLine(r.pack) : ''
  if (r.food) parts.push(`Remembered from this barcode: ${name} is ${r.food}.`)
  if (r.noneFit) parts.push(`Remembered from this barcode: none of the listed foods fit ${name}.`)
  if (pack) parts.push(`${r.food || r.noneFit ? 'Also remembered' : 'Remembered from this barcode'}: ${pack}. Check it if the pack looks different.`)
  if (r.packIs === 'otherSize') parts.push(`The label gives another size now, so the old pack weight (${packLine(r.pack)}) isn’t used.`)
  if (r.packIs === 'otherBarcode') parts.push(`This is another barcode for ${name}. Its pack weight is ${packLine(r.pack)}. Check that it fits this pack.`)
  return parts.join(' ')
}

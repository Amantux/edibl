import { describe, expect, it } from 'vitest'
import { rememberedLine } from '../remembered'

const pack = { unit: 'tin', net: 400, drained: 240, weightUnit: 'g' }
const none = { food: null, noneFit: false, pack: null, packIs: null }

describe('what a barcode brought back', () => {
  it('says nothing when there is nothing to say', () => {
    expect(rememberedLine(null, 'Beans')).toBe('')
    expect(rememberedLine(undefined, 'Beans')).toBe('')
  })
  it('names the food and the weight, and asks to check the weight', () => {
    expect(rememberedLine({ ...none, food: 'Honey', pack, packIs: 'remembered' }, 'Jar'))
      .toBe('Remembered from this barcode: Jar is Honey. Also remembered: 1 tin holds 400 g, 240 g drained. Check it if the pack looks different.')
  })
  it('says "none of these" too', () => {
    expect(rememberedLine({ ...none, noneFit: true }, 'Jar')).toContain('none of the listed foods fit Jar')
  })
  it('says why an old weight is not used', () => {
    expect(rememberedLine({ ...none, pack, packIs: 'otherSize' }, 'Jar')).toMatch(/another size now.*isn’t used/)
  })
  it('questions a weight that was given for another barcode', () => {
    expect(rememberedLine({ ...none, pack, packIs: 'otherBarcode' }, 'Jar')).toMatch(/another barcode for Jar.*Check that it fits/)
  })
})

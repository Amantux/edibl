import { describe, expect, it } from 'vitest'
import { aboutLine, asWeight, summary, volumeName, warning } from '../measure'

// The shape of GET /own-foods/measures, with the sizes the server sends.
const cup = { label: 'cup', amount: '1', unit: 'cup', ml: 236.5882365 }
const third = { label: '⅓ cup', amount: '1/3', unit: 'cup', ml: 78.8627455 }
const tbsp = { label: 'tablespoon', amount: '1', unit: 'tbsp', ml: 14.78676478125 }
const options = {
  volumes: [tbsp, third, cup],
  weights: [{ label: 'grams', unit: 'g', grams: 1 }, { label: 'ounces', unit: 'oz', grams: 28.349523125 }],
  plausible: [0.05, 2],
}
const say = (volume, weight, weightUnit = 'g', similar) => summary({ volume, weight, weightUnit, similar }, options)
const doubt = (volume, weight, weightUnit = 'g') => warning({ volume, weight, weightUnit }, options)

describe('the summary line', () => {
  it('says what one spoonful then weighs', () => {
    expect(say(cup, '250')).toBe('1 cup = 250 g, so 1 tablespoon is about 16 g.')
    expect(say(third, '80')).toBe('⅓ cup = 80 g, so 1 tablespoon is about 15 g.')
    expect(say(cup, '8', 'oz')).toBe('1 cup = 8 oz, so 1 tablespoon is about 0.5 oz.')
  })
  it('measures a spoonful against the cup', () => {
    expect(say(tbsp, '15')).toBe('1 tablespoon = 15 g, so 1 cup is about 240 g.')
  })
  it('says "about", and like what, for a copied weight', () => {
    expect(say(cup, '125', 'g', 'Flour')).toBe('1 cup is about 125 g, like flour, so 1 tablespoon is about 7.8 g.')
  })
  it.each(['', ' ', '0', '-5', 'lots', 'NaN', 'Infinity', '1e3', '1_000', '0x10', null, undefined])('is silent for %s', (w) => {
    expect(say(cup, w)).toBe('')
    expect(doubt(cup, w)).toBe('')
  })
})

describe('the warning', () => {
  it.each([
    [cup, '1200', 'g', '1,200 g is very heavy for 1 cup. Did you mean 120 g?'],
    [cup, '2', 'g', '2 g is very light for 1 cup. Did you mean 2 oz?'],
    [cup, '250', 'oz', '250 oz is very heavy for 1 cup. Did you mean 250 g?'],
    [tbsp, '150', 'g', '150 g is very heavy for 1 tablespoon. Did you mean 15 g?'],
  ])('names the likely slip', (v, w, u, text) => expect(doubt(v, w, u)).toBe(text))
  it.each([[cup, '125'], [cup, '339'], [cup, '15'], [tbsp, '21']])('leaves real foods alone', (v, w) => {
    expect(doubt(v, w)).toBe('')
  })
  it('still says something when no slip explains it', () => {
    expect(doubt(cup, '99999999')).toBe('99,999,999 g is very heavy for 1 cup. Check it before you save.')
  })
})

it('still says "about" when the food it was copied from is off the list', () => {
  expect(summary({ volume: cup, weight: '125', weightUnit: 'g', estimate: true }, options))
    .toBe('1 cup is about 125 g, so 1 tablespoon is about 7.8 g.')
})
it('names the ingredients whose amount leaned on a copied weight', () => {
  expect(aboutLine([{ name: 'Paste', consumed: 1, estimated: true }, { name: 'Rice', consumed: 1, estimated: false },
    { name: 'Jam', consumed: 0, estimated: true }])).toMatch(/only about right for: Paste \(/)
  expect(aboutLine([{ name: 'Rice', consumed: 1, estimated: false }])).toBe('')
})
it('reads a comma as a decimal point', () => expect(asWeight('7,5')).toBe(7.5))
it('names an amount that is not one of the choices', () => expect(volumeName('2', 'cup', options)).toBe('2 cup'))

import { describe, expect, it } from 'vitest'
import { aboutLine, foodChanges, itemChanges, itemLine, packLine, rowProblem, rowsFrom, withUnit, asWeight, summary, volumeName, warning } from '../measure'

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

describe('weight per item', () => {
  const clove = { item: 'clove', weight: 5, weightUnit: 'g', source: 'person' }
  const egg = { item: 'egg', weight: 44, weightUnit: 'g', source: 'listed' }
  it.each([[clove, '1 clove weighs 5 g'], [egg, '1 egg is about 44 g (usual weight)'],
    [{ ...clove, item: 'whole one' }, 'One weighs 5 g'], [{ ...clove, weight: '' }, ''], [{ ...clove, item: ' ' }, '']])(
    'puts %o into words', (i, text) => expect(itemLine(i)).toBe(text))
  it.each([[{ net: 400, drained: 240 }, '1 tin holds 400 g, 240 g drained'], [{ net: 400, drained: null }, '1 tin holds 400 g'],
    [{ net: null, drained: 240 }, '1 tin holds 240 g drained'], [{ net: null, drained: null }, '']])(
    'says what a pack holds: %o', (w, text) => expect(packLine({ unit: 'tin', weightUnit: 'g', ...w })).toBe(text))
  it('says "about" while nobody has said that the weight fits', () =>
    expect(packLine({ unit: 'tin', weightUnit: 'g', net: 400, unsure: true })).toBe('1 tin holds about 400 g'))
  it('never turns an estimate into a weighed figure when a unit is tapped', () => {
    expect(withUnit(rowsFrom([egg])[0], 'g')).toEqual(rowsFrom([egg])[0])
    expect(withUnit(rowsFrom([egg])[0], 'oz')).toMatchObject({ weight: '', weightUnit: 'oz' })
    expect(withUnit(rowsFrom([clove])[0], 'oz')).toMatchObject({ weight: '5', weightUnit: 'oz', source: 'person' })
  })
  it('sends only what changed', () => {
    const rows = rowsFrom([clove, egg])
    expect(itemChanges([clove, egg], rows)).toEqual([])
    rows[1] = { ...rows[1], weight: '50', source: 'person' }
    expect(itemChanges([clove, egg], rows)).toEqual([{ item: 'egg', weight: '50', weightUnit: 'g', source: 'person' }])
    expect(itemChanges([clove, egg], [rows[1]])[0]).toEqual({ item: 'clove', weight: null })
  })
  it('does not drop a half-filled row without a word', () => {
    const blank = { item: '', weight: '', weightUnit: 'g', source: 'person' }
    expect(rowProblem([blank])).toBe('')
    expect(rowProblem([{ ...blank, item: 'clove' }])).toMatch(/How much does 1 clove weigh/)
    expect(rowProblem([{ ...blank, weight: '5' }])).toMatch(/Say what/)
    expect(rowProblem([{ ...blank, item: 'clove', weight: 'x' }])).toMatch(/above zero/)
  })
})

describe('what an edit of a food sends', () => {
  const cupWeight = { kind: 'volume', name: '1 cup', amount: '1', unit: 'cup', weight: 270, weightUnit: 'g', source: 'similar', similarTo: 'usda:1' }
  const food = { name: 'Paste', description: 'Hot', measures: [cupWeight] }
  const body = { name: 'Paste', description: 'Hot', items: [], measures: [{ ...cupWeight, weight: '270' }] }
  it('leaves out what is the same, so an old tab cannot undo a newer change', () => {
    expect(foodChanges(food, body)).toEqual({ items: [] })
    expect(foodChanges({ ...food, measures: [] }, { ...body, measures: [] })).toEqual({ items: [] })
    expect(foodChanges(food, { ...body, name: 'Chilli', description: '' })).toEqual({ items: [], name: 'Chilli', description: '' })
  })
  it('sends a cup weight that was changed, made their own, or taken out', () => {
    for (const m of [{ weight: '271' }, { amount: '1/2' }, { weightUnit: 'oz' }, { source: 'person' }, { similarTo: 'usda:2' }]) {
      const measures = [{ ...body.measures[0], ...m }]
      expect(foodChanges(food, { ...body, measures })).toEqual({ items: [], measures })
    }
    expect(foodChanges(food, { ...body, measures: [] })).toEqual({ items: [], measures: [] })
  })
})

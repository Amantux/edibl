import { describe, expect, it } from 'vitest'
import { asMeasure, ending, foundOf, groups, itemName, itemNow, merge, notes, resolved, webLink, withItem, repeats } from '../lookup'
import { foodChanges, itemChanges, itemLine, packLine, volumeOf } from '../measure'

const tbsp = 14.78676478125
const options = {
  items: ['whole one', 'egg', 'clove', 'slice'],
  volumes: [{ label: 'tablespoon', amount: '1', unit: 'tbsp', ml: tbsp }, { label: '¼ cup', amount: '1/4', unit: 'cup', ml: 4 * tbsp },
    { label: '⅓ cup', amount: '1/3', unit: 'cup', ml: (16 * tbsp) / 3 }, { label: 'cup', amount: '1', unit: 'cup', ml: 16 * tbsp }, { label: 'ml', amount: '1', unit: 'ml', ml: 1 }],
  weights: [{ label: 'grams', unit: 'g', grams: 1 }],
}
const ok = { status: 'ok', reason: null, message: null }
const not = { status: 'skipped', reason: 'not_asked', message: 'Not asked for.' }
const answer = (more = {}) => ({ measures: [], weights: [], foods: [], description: null,
  sources: [{ id: 's1', kind: 'packet', title: 'Open Food Facts', url: null }, { id: 's2', kind: 'web', title: 'A shop', url: 'https://www.shop.example/a' }],
  ...more, status: { packet: ok, photo: not, foodcore: ok, web: not, ...more.status } })
const spoon = (grams, source, more) => ({ amount: 1, unit: 'tbsp', grams, gramsPerMl: grams / tbsp, quote: 'q', caution: [], sources: [source], ...more })
const cookie = (grams, source, more) => ({ per: 'item', item: 'cookies', kind: null, grams, quote: 'q', caution: [], sources: [source], division: null, ...more })
const pack = (kind, grams) => ({ per: 'pack', item: null, kind, grams, quote: 'q', caution: [], sources: ['s1'], division: null })

describe('rows', () => {
  const show = (more) => groups(resolved(answer(more)), options)
  it('puts answers about one thing together and says when they do not agree', () => {
    const [cups, item, net, drained] = show({ measures: [spoon(15, 's1'), { ...spoon(20, 's2'), amount: 0.25, unit: 'cup', grams: 80, gramsPerMl: 80 / (4 * tbsp) }],
      weights: [pack('net', 400), cookie(11, 's1'), pack('drained', 240), cookie(12, 's2')].sort((a) => (a.per === 'item' ? -1 : 1)) })
    expect(cups.rows.map((r) => r.says)).toEqual(['1 tablespoon: 15 g', '¼ cup: 80 g'])
    expect(cups.rows.map((r) => r.also)).toEqual(['That is about 240 g a cup', 'That is about 320 g a cup'])
    expect(cups.differ).toBe(true)
    // Kept with the number, on every row and once.
    expect(cups.rows.map((r) => r.found.caution)).toEqual([['sources disagree'], ['sources disagree']])
    expect(item).toMatchObject({ title: '1 cookie', differ: false })
    // Net and drained are different facts, never two answers.
    expect([net.title, drained.title, net.differ]).toEqual(['A whole pack', 'A pack, drained', false])
  })
  it('shows the division behind the weight of one', () => {
    const [g] = show({ weights: [cookie(11.33, 's1', { division: { grams: 34, count: 3 } })] })
    expect(g.rows[0].also).toBe('34 g ÷ 3 = 11.33 g each')
  })
  it('keeps the page of the first source, whose quote it is', () => {
    const [g] = show({ measures: [spoon(15, 's2', { sources: ['s2', 's1'] })] })
    expect(g.rows[0].found).toEqual({ title: 'A shop', url: 'https://www.shop.example/a', quote: 'q', caution: [] })
  })
  it('links only to web addresses', () => {
    expect(['javascript:alert(1)', 'data:text/html,x', '//a.example', 'https://', '', null].map(webLink)).toEqual(Array(6).fill(null))
    expect(foundOf({ quote: null, sources: [{ title: 'T', url: 'javascript:x' }] })).toEqual({ title: 'T', url: null, quote: '', caution: [] })
  })
  it('uses the measures of the form', () => {
    expect(asMeasure({ amount: 0.25, unit: 'cup' }, options)).toEqual({ amount: '1/4', unit: 'cup' })
    expect(asMeasure({ amount: 0.33, unit: 'cup' }, options)).toEqual({ amount: '1/3', unit: 'cup' })
    expect(asMeasure({ amount: 2, unit: 'tbsp' }, options)).toEqual({ amount: '2', unit: 'tbsp' })
    expect(asMeasure({ amount: 0.5, unit: 'l' }, options)).toEqual({ amount: '500', unit: 'ml' })
    expect(volumeOf('2', 'tbsp', options).ml).toBeCloseTo(2 * tbsp)
    expect(volumeOf('1/2', 'cup', options).ml).toBeCloseTo(8 * tbsp)
  })
  it.each([['cookies', 'cookie'], ['berries', 'berry'], ['cloves', 'clove'], ['eggs', 'egg'], ['tomatoes', 'tomato'], ['slices', 'slice'],
    ['loaves', 'loaf'], ['peaches', 'peach'], ['asparagus', 'asparagus'], ['oat cookies', 'oat cookie'], ['Egg', 'egg']])('names one of %s', (many, one) => {
    expect(itemName(many, options.items)).toBe(one)
  })
})

describe('a second lookup', () => {
  const web = { status: { web: ok }, measures: [spoon(15, 's1'), spoon(18, 's2')] }
  it('keeps what a paid source found when it was not asked again, or failed', () => {
    const failed = { status: 'failed', reason: 'timeout', message: 'The lookup took too long.' }
    for (const status of [not, failed]) {
      const both = merge(resolved(answer(web)), resolved(answer({ measures: [spoon(15, 's1')], status: { web: status } })))
      expect(both.measures.map((m) => m.grams)).toEqual([15, 18])
      expect(both.status.web).toEqual(status === not ? ok : failed)
    }
  })
  it('replaces it when the source answered again, and never doubles a row', () => {
    const again = merge(resolved(answer(web)), resolved(answer({ status: { web: ok }, measures: [spoon(15, 's1')] })))
    expect(again.measures.map((m) => m.grams)).toEqual([15])
    const photo = resolved(answer({ status: { photo: ok }, measures: [spoon(15, 's1'), spoon(18, 's1')] }))
    expect(merge(resolved(answer(web)), photo).measures).toHaveLength(2)
  })
  it('keeps what the packet said when only a photo was read', () => {
    const packet = resolved(answer({ measures: [spoon(15, 's1')] }))
    const photo = merge(packet, resolved(answer({ status: { packet: not, photo: ok } })))
    expect(photo.measures.map((m) => m.grams)).toEqual([15])
    expect(photo.status.packet).toEqual(ok)
    expect(merge(packet, resolved(answer())).measures).toEqual([])      // asked again: replaced
  })
  it('knows when a kind of food only repeats the name', () => {
    expect(['Sunita tahini', 'TAHINI'].map((n) => repeats('Tahini', n))).toEqual([true, true])
    expect(repeats('Peanut butters', 'Smooth peanut butter')).toBe(true)
    expect(repeats('Tomato sauces', 'Tomatoes')).toBe(false)
    expect(repeats('Honeys', '')).toBe(false)
  })

  it('keeps a written description when the next one was refused', () => {
    const status = (reason) => ({ ...answer().status, description: { status: 'empty', reason } })
    const old = resolved({ ...answer(), writtenDescription: { text: 'A paste.' } })
    expect(merge(old, resolved({ ...answer(), status: status('no_description') })).written).toBe('A paste.')
    expect(merge(old, resolved({ ...answer(), writtenDescription: { text: 'New.' } })).written).toBe('New.')
  })

  it('has the description as a row of its own, kept when the packet was not asked again', () => {
    const packet = resolved({ ...answer(), description: { text: 'Honeys', sources: ['s1'] } })
    const [g] = groups(merge(packet, resolved(answer({ status: { packet: not, web: ok } }))), options)
    expect([g.kind, g.rows[0].says, g.rows[0].found.title]).toEqual(['description', 'Honeys', packet.description.sources[0].title])
    expect(merge(packet, resolved(answer())).description).toBe(null)      // asked again: gone
    expect(ending({ problem: '', result: {} }, 1, true, true)).toBe('1 weight and a description found.')
    expect(ending({ problem: '', result: {} }, 0, true, true)).toBe('A description found. No weight found for this form.')
  })
  it('says how it ended', () => {
    const state = { problem: '', result: {} }
    expect(ending({ problem: '', result: null }, 0, false)).toBe('')
    expect(ending(state, 1, true)).toBe('1 weight found.')
    expect(ending(state, 2, true)).toBe('2 weights found.')
    expect(ending(state, 0, true)).toBe('No weight found for this form.')
    expect(ending({ ...state, problem: 'Search stopped.' }, 2, true)).toBe('Search stopped.')
  })
  it('gives the reason of each source with nothing, but not of one with its own button', () => {
    const empty = { status: 'empty', reason: 'no_standard_food', message: 'No exact match for this name.' }
    expect(notes(answer({ status: { foodcore: empty } }).status)).toEqual([{ kind: 'foodcore', name: 'List of foods', text: empty.message }])
  })
})

describe('an accepted weight', () => {
  const row = { kind: 'item', item: 'cookie', grams: 11.33, found: { title: 'A shop', url: 'https://a.example', quote: 'q' } }
  it('goes in as an estimate with its source, in place of the same item', () => {
    const rows = withItem([{ item: 'cookies', weight: '9', weightUnit: 'g', source: 'person' }, { item: '', weight: '' }, { item: 'clove', weight: '5' }], row, [])
    expect(rows.map((r) => r.item)).toEqual(['cookie', 'clove'])
    expect(itemLine(rows[0])).toBe('1 cookie is about 11.33 g')
    expect(itemNow(rows, row, [])).toEqual({ used: true, says: '11.33 g' })
    expect(itemNow([{ ...rows[0], source: 'person' }], row, []).used).toBe(false)
    expect(itemChanges([], [rows[0]])).toEqual([{ item: 'cookie', weight: '11.33', weightUnit: 'g', source: 'found', found: row.found }])
    expect(itemChanges([], [{ ...rows[0], source: 'person' }])[0]).not.toHaveProperty('found')
  })
  it('makes a pack say "about" for that weight only', () => {
    expect(packLine({ unit: 'tin', net: 400, drained: 240, weightUnit: 'g', found: { drained: row.found } })).toBe('1 tin holds 400 g, about 240 g drained')
  })
  it('is sent again only when another page was chosen', () => {
    const m = { kind: 'volume', amount: '1', unit: 'tbsp', weight: 15, weightUnit: 'g', source: 'found', found: row.found }
    const sent = (found) => foodChanges({ name: 'T', measures: [m] }, { name: 'T', description: '', items: [], measures: [{ ...m, weight: '15', found }] })
    expect(sent({ ...row.found })).toEqual({ items: [] })
    expect(sent({ ...row.found, url: 'https://b.example' }).measures).toHaveLength(1)
  })
})

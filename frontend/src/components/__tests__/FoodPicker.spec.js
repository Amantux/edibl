/** What the picker shows. Tapping it is covered by e2e/test_match_foods.py. */
import { describe, expect, it } from 'vitest'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import FoodPicker from '../FoodPicker.vue'
import { foodLabel } from '../../utils/foodLabel'

const render = (props) => renderToString(createSSRApp(FoodPicker, { add: async () => {}, ...props }))
const FOODS = [{ foodKey: 'a', name: 'Cheese, cheddar, sharp, sliced' }, { foodKey: 'b', name: 'Honey' }]

describe('FoodPicker', () => {
  it('offers each suggestion as a button carrying its exact name', async () => {
    const html = await render({ suggestions: FOODS })
    expect(html.match(/class="food"/g)).toHaveLength(2)
    expect(html).toContain('title="Cheese, cheddar, sharp, sliced"')
    expect(html).not.toContain('Closest match')
  })

  it('labels only the first suggestion when there is one clear match', async () => {
    const html = await render({ suggestions: FOODS, strong: true })
    expect(html.match(/Closest match/g)).toHaveLength(1)
    expect(html.indexOf('Closest match')).toBeLessThan(html.indexOf('Honey'))
  })

  it('says what to do when there is nothing to suggest', async () => {
    expect(await render({ suggestions: [] })).toContain('No suggestions for this one')
  })

  it('says when it isn’t sure, and what to do instead', async () => {
    const html = await render({ suggestions: [], withheld: true, skippable: true })
    expect(html).toContain('Edibl isn’t sure what this is, so it isn’t suggesting anything. Search, add your own, or skip for now.')
    expect(html).not.toContain('No suggestions for this one')
    expect(await render({ suggestions: [], withheld: true })).not.toContain('skip')
  })

  it('says which words it matched on when it did not understand the rest', async () => {
    expect(await render({ suggestions: FOODS, matchedOn: 'Milk' })).toContain('Matched on “Milk” only</strong>, not the rest of the name')
    expect(await render({ suggestions: FOODS })).not.toContain('Matched on')
  })

  it('takes no taps while disabled', async () => {
    expect((await render({ suggestions: FOODS, disabled: true })).match(/disabled/g)).toHaveLength(3)   // and "Add a food"
  })

  it('marks a food the household added, and offers to edit only that one', async () => {
    const html = await render({ suggestions: [
      { foodKey: 'own:1', name: 'Gochujang, hot, red', own: true, description: 'Chilli paste' }, ...FOODS] })
    expect(html.match(/Added by you/g)).toHaveLength(1)
    expect(html.match(/aria-label="Edit /g)).toHaveLength(1)
    expect(html).toContain('Gochujang, hot, red')       // never cut up like a USDA name
    expect(html).toContain('Chilli paste')
  })
})

describe('foodLabel', () => {
  it.each([
    ['Butter, salted', 'Butter, salted', ''],
    ['Cheese, cheddar, sharp, sliced', 'Cheese, cheddar,', 'sharp, sliced'],
    ['Honey', 'Honey', ''],
    ['Flour (wheat, white), plain, sifted', 'Flour (wheat, white), plain,', 'sifted'],
    ['', '', ''],
    [undefined, '', ''],
  ])('splits %s without changing a word', (name, main, rest) => {
    expect(foodLabel(name)).toEqual({ main, rest })
  })
})

/** What the picker shows. Tapping it is covered by e2e/test_match_foods.py. */
import { describe, expect, it } from 'vitest'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import FoodPicker from '../FoodPicker.vue'
import { foodLabel } from '../../utils/foodLabel'

const render = (props) => renderToString(createSSRApp(FoodPicker, props))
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

  it('says why it holds back when the name rules the usual foods out', async () => {
    const html = await render({ suggestions: [], withheld: true })
    expect(html).toContain('so Edibl doesn’t guess')
    expect(html).not.toContain('No suggestions for this one')
  })

  it('takes no taps while disabled', async () => {
    expect((await render({ suggestions: FOODS, disabled: true })).match(/disabled/g)).toHaveLength(2)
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

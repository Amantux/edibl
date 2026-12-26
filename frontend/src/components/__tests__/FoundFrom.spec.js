import { expect, it } from 'vitest'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import FoundFrom from '../FoundFrom.vue'

const render = (found) => renderToString(createSSRApp(FoundFrom, { found }))

it('shows a stranger’s words as text, and links only to a web address', async () => {
  const html = await render({ title: '<img src=x onerror=alert(1)>', url: 'https://www.shop.example/a', quote: '<b>1 tbsp</b>' })
  expect(html).not.toMatch(/<img|<b>/)
  expect(html).toContain('href="https://www.shop.example/a"')
  expect(html).toContain('(shop.example)')
  expect(html).toContain('rel="noopener noreferrer"')
  expect(await render({ title: 'T', url: 'javascript:alert(1)', quote: '' })).not.toMatch(/<a|javascript/)
})

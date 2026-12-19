/**
 * The banner is a security warning about the owner's plain-HTTP LAN opt-in:
 * it must appear exactly when allowInsecureLan is true, and never otherwise —
 * not when the field is missing (older backend), not when the opt-in is off.
 */
import { describe, expect, it } from 'vitest'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import InsecureLanNotice from '../InsecureLanNotice.vue'

const TEXT = 'Plain HTTP is allowed on your local network; prompts and keys travel unencrypted.'

async function render(props) {
  return renderToString(createSSRApp(InsecureLanNotice, props))
}

describe('InsecureLanNotice', () => {
  it('renders the warning when the opt-in is on', async () => {
    const html = await render({ allowInsecureLan: true })
    expect(html).toContain(TEXT)
  })

  it('renders nothing when the opt-in is off', async () => {
    expect(await render({ allowInsecureLan: false })).not.toContain(TEXT)
  })

  it('defaults to off when the field is absent', async () => {
    // A settings response without the field (older backend, failed load) must
    // never show the banner.
    expect(await render({})).not.toContain(TEXT)
  })
})
/**
 * The first-run AI notice must appear exactly when AI features are disabled
 * (enabled:false) and never when they are enabled. Its whole job is to point at
 * the real configuration surface — Settings → AI, the hash route #/settings —
 * instead of rebuilding the provider form inside the chat widget. These tests
 * keep that true and lock the deep-link shape.
 */
import { describe, expect, it } from 'vitest'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import AiSetupNotice from '../AiSetupNotice.vue'

// Mirrors the backend SETUP_MESSAGE (assistant.py): lead with Settings → AI.
const GUIDANCE =
  'The chat assistant needs an LLM. Open Settings → AI and set a provider — ' +
  'ollama, openai, or anthropic — with its base URL, key, and model.'

async function render(props) {
  return renderToString(createSSRApp(AiSetupNotice, props))
}

describe('AiSetupNotice', () => {
  it('renders the guidance and a Settings deep link when AI is disabled', async () => {
    const html = await render({ enabled: false, setup: GUIDANCE })
    expect(html).toContain(GUIDANCE)
    expect(html).toContain('Open AI settings')
    // The deep link is the hash route to the Settings surface (router /settings).
    expect(html).toContain('#/settings')
  })

  it('renders nothing when AI is enabled', async () => {
    const html = await render({ enabled: true, setup: GUIDANCE })
    expect(html).not.toContain(GUIDANCE)
    expect(html).not.toContain('Open AI settings')
    expect(html).not.toContain('#/settings')
  })

  it('still offers the Settings link when guidance has not loaded yet', async () => {
    // A failed/early config load leaves `setup` empty; the deep link is the one
    // thing that must always be reachable so there is never a dead end.
    const html = await render({ enabled: false, setup: '' })
    expect(html).toContain('Open AI settings')
    expect(html).toContain('#/settings')
  })

  it('defaults to showing the notice when enabled is absent (treated as disabled)', async () => {
    // An older backend or a failed load omits `enabled`; the widget treats that
    // as "not set up", so the notice must still render.
    const html = await render({ setup: GUIDANCE })
    expect(html).toContain('Open AI settings')
    expect(html).toContain('#/settings')
  })
})
/**
 * The Settings 'Test connection' button turns the backend verdict into one
 * message: green "Connected — N models" when the provider answered, red with
 * the reason (and where the fix goes) otherwise. These tests lock that
 * mapping — including that nothing key-like in a verdict can leak into the
 * message, since the form's API key is write-only everywhere else.
 */
import { describe, it, expect } from 'vitest'
import { verdictMessage } from './testVerdict'

describe('verdictMessage', () => {
  it('renders a green Connected message with the model count when reachable', () => {
    const m = verdictMessage({ configured: true, guard_ok: true, guard_reason: null,
      reachable: true, model_count: 3, provider: 'ollama', hint: null })
    expect(m.ok).toBe(true)
    expect(m.text).toContain('Connected')
    expect(m.text).toContain('3')
  })

  it('keeps the hint of a reachable server', () => {
    const m = verdictMessage({ reachable: true, model_count: 1, hint: 'The key is not used' })
    expect(m.ok).toBe(true)
    expect(m.text).toContain('available. The key is not used.')
  })

  it('still reports Connected with 0 models when the server lists none', () => {
    const m = verdictMessage({ reachable: true, model_count: 0 })
    expect(m.ok).toBe(true)
    expect(m.text).toContain('0')
  })

  it('renders the guard reason (which names the fix) without a redundant note', () => {
    const reason = 'plain HTTP base URLs are only allowed on loopback/private LAN networks'
    const m = verdictMessage({ configured: true, guard_ok: false, guard_reason: reason,
      reachable: false, model_count: 0, hint: reason })
    expect(m.ok).toBe(false)
    expect(m.text).toContain(reason)
    expect(m.text).not.toContain('Check the provider')
  })

  it('adds the standing check-note when the ping failed and nothing else explains it', () => {
    const m = verdictMessage({ configured: true, guard_ok: true, guard_reason: null,
      reachable: false, model_count: 0, provider: 'ollama', hint: 'ConnectError: connection refused' })
    expect(m.ok).toBe(false)
    expect(m.text).toContain('ConnectError: connection refused')
    expect(m.text).toContain('Check the provider')
  })

  it('surfaces the not-configured hint (choose a provider)', () => {
    const m = verdictMessage({ configured: false, guard_ok: true, guard_reason: null,
      reachable: false, model_count: 0, provider: 'none',
      hint: 'Choose an AI provider (ollama, openai, or anthropic) in Settings -> AI.' })
    expect(m.ok).toBe(false)
    expect(m.text).toContain('Choose an AI provider')
  })

  it('treats the homeassistant verdict as informational — hint alone, no check-note', () => {
    const m = verdictMessage({ configured: true, guard_ok: true, guard_reason: null,
      reachable: false, model_count: 0, provider: 'homeassistant',
      hint: "Models are managed in Home Assistant's Ollama integration." })
    expect(m.ok).toBe(false)
    expect(m.text).toContain('Home Assistant')
    expect(m.text).not.toContain('Check the provider')
  })

  it('degrades gracefully on a missing or malformed verdict', () => {
    expect(verdictMessage(null).ok).toBe(false)
    expect(verdictMessage({}).text).toContain('the provider did not answer')
  })

  it('never echoes an api-key-like field into the message', () => {
    const good = verdictMessage({ reachable: true, model_count: 1, apiKey: 'sk-secret-123' })
    const bad = verdictMessage({ reachable: false, hint: 'boom', apiKey: 'sk-secret-123' })
    expect(good.text + bad.text).not.toContain('sk-secret-123')
  })
})
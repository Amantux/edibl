import { describe, expect, it } from 'vitest'
import { importBodies, keyNote, olderUrl, probeBody, saveBody, showConnection } from './aiConnection'

const GW = 'https://gw.example/v1'
const conn = (o = {}) => ({ baseUrl: '', defaultUrl: 'https://api.openai.com/v1', ownKey: false,
  keyServer: '', keyWithheld: false, keyUnconfirmed: false, olderUrl: '', ...o })
const connections = {
  openai: conn({ baseUrl: GW, ownKey: true, keyServer: 'https://gw.example' }),
  anthropic: conn({ defaultUrl: 'https://api.anthropic.com' }),
  ollama: conn({ defaultUrl: 'http://localhost:11434' }),
}
const saved = { provider: 'openai', baseUrl: GW, model: 'm', agentId: '' }
const form = (o = {}) => ({ provider: 'openai', baseUrl: GW, model: 'm', apiKey: '', agentId: '', ...o })
const pick = (f, provider) => { f.provider = provider; showConnection(f, connections); return f }

describe('changing the provider', () => {
  it('shows the selected provider’s own URL and drops what was typed', () => {
    const f = pick(form({ apiKey: 'typed', clearApiKey: true }), 'anthropic')
    expect(f).toMatchObject({ baseUrl: '', apiKey: '', clearApiKey: false, apiKeySet: false })
    expect(pick(f, 'openai')).toMatchObject({ baseUrl: GW, apiKeySet: true })
  })

  it('asks for models at that URL', () => {
    expect(probeBody(pick(pick(form(), 'anthropic'), 'openai'))).toEqual({ provider: 'openai', baseUrl: GW })
  })

  it.each(['', 'anthropic', 'homeassistant'])('saves only the choice (%s)', (p) => {
    expect(saveBody(pick(form(), p), saved, connections[p])).toEqual({ provider: p })
  })

  it('works before the settings have loaded', () => {
    const f = form()
    showConnection(f, undefined)
    expect(f.baseUrl).toBe('')
  })
})

describe('saveBody', () => {
  it('sends nothing for a form nobody touched', () => {
    expect(saveBody(form(), saved, connections.openai)).toEqual({})
    expect(saveBody({ provider: '', baseUrl: '', model: '' }, { provider: '', model: '' })).toEqual({})
  })

  it('sends a URL or key with the provider it was typed for', () => {
    expect(saveBody(form({ apiKey: 'k' }), saved, connections.openai)).toEqual({ provider: 'openai', baseUrl: GW, apiKey: 'k' })
    expect(saveBody(form({ baseUrl: '' }), saved, connections.openai)).toEqual({ provider: 'openai', baseUrl: '' })
    expect(saveBody(form({ clearApiKey: true }), saved, connections.openai)).toEqual({ provider: 'openai', clearApiKey: true })
  })

  it('ignores a key of only spaces', () => {
    expect(saveBody(form({ apiKey: '  ' }), saved, connections.openai)).toEqual({})
    expect(probeBody(form({ apiKey: ' ' }))).not.toHaveProperty('apiKey')
    expect(probeBody(form({ apiKey: ' k ' })).apiKey).toBe('k')
  })

  it('sends model and agent id only when changed', () => {
    expect(saveBody(form({ model: 'n' }), saved, connections.openai)).toEqual({ model: 'n' })
    expect(saveBody(form({ agentId: 'a' }), saved, connections.openai)).toEqual({ agentId: 'a' })
  })

  it('never sends a URL or key for Home Assistant or none', () => {
    for (const provider of ['homeassistant', '']) {
      expect(saveBody(form({ provider, apiKey: 'k' }), saved)).toEqual({ provider })
    }
  })

  it('sends the default on screen with a key and a blank URL', () => {
    const shown = connections.anthropic.defaultUrl
    const f = pick(form(), 'anthropic')
    expect(saveBody(f, saved, connections.anthropic)).not.toHaveProperty('defaultUrl')
    f.baseUrl = ''
    expect(saveBody(f, saved, connections.anthropic, { confirmKey: true })).toMatchObject({ baseUrl: '', defaultUrl: shown })
    f.apiKey = 'k'
    expect(saveBody(f, saved, connections.anthropic).defaultUrl).toBe(shown)
    expect(probeBody(f, connections.anthropic).defaultUrl).toBe(shown)
    f.baseUrl = GW
    expect(saveBody(f, saved, connections.anthropic)).not.toHaveProperty('defaultUrl')
    expect(probeBody(f, connections.anthropic)).not.toHaveProperty('defaultUrl')
  })

  it('confirms for the provider on screen', () => {
    expect(saveBody(form(), saved, connections.openai, { confirmKey: true }))
      .toEqual({ provider: 'openai', baseUrl: GW, confirmKey: true })
  })
})

describe('probeBody', () => {
  it('names the area, and always the URL on screen', () => {
    expect(probeBody(form({ baseUrl: ' ', apiKey: 'k' }), undefined, 'enrich'))
      .toEqual({ provider: 'openai', area: 'enrich', baseUrl: '', apiKey: 'k' })
    expect(probeBody(form({ provider: '' }), undefined, 'enrich')).toEqual({ provider: '', area: 'enrich' })
  })
})

describe('keyNote', () => {
  const note = (f, c) => keyNote(form(f), c, 'OpenAI')

  it('is silent while the key is used, or another is typed', () => {
    expect(note({}, connections.openai)).toBeNull()
    expect(note({ baseUrl: 'https://gw.example/v2' }, connections.openai)).toBeNull()
    expect(note({ baseUrl: 'https://b.example', apiKey: 'k' }, connections.openai)).toBeNull()
    expect(note({}, undefined)).toBeNull()
  })

  it('names both servers as soon as the URL is edited', () => {
    for (const [baseUrl, server] of [['https://b.example/v1', 'https://b.example'],
      ['', 'https://api.openai.com'], ['http://gw.example/v1', 'http://gw.example']]) {
      const n = note({ baseUrl }, connections.openai)
      expect(n.text).toContain('is for https://gw.example,')
      expect(n.text).toContain(`not sent to ${server}.`)
      expect(n.confirm).toBeUndefined()
    }
  })

  it('says so for a saved URL the key is not for', () => {
    const c = conn({ baseUrl: 'https://b.example', ownKey: true, keyServer: 'https://gw.example', keyWithheld: true })
    expect(note({ baseUrl: 'https://b.example' }, c).text).toContain('https://gw.example')
  })

  it('does not warn when a task goes back to chat’s server and key', () => {
    const c = conn({ baseUrl: 'https://b.example', keyServer: 'https://gw.example', keyWithheld: true })
    expect(note({ baseUrl: '' }, c)).toBeNull()
  })

  it('offers an older key for the provider and server on screen', () => {
    const c = conn({ keyUnconfirmed: true })
    expect(note({ baseUrl: '' }, c).confirm).toBe('Use it for OpenAI at https://api.openai.com')
    expect(note({ baseUrl: GW }, c).confirm).toBe('Use it for OpenAI at https://gw.example')
  })

  it('asks about the older address before offering the key', () => {
    const c = conn({ keyUnconfirmed: true, olderUrl: GW })
    const f = pick(form(), 'openai')
    f.baseUrl = ''
    expect(olderUrl(f, c)).toBe(GW)
    expect(keyNote(f, c, 'OpenAI').text).toContain('Enter it again')
    expect(keyNote(f, c, 'OpenAI').confirm).toBeUndefined()
    f.olderUrlDone = true                       // “No”
    expect(olderUrl(f, c)).toBe('')
    expect(keyNote(f, c, 'OpenAI').confirm).toContain('api.openai.com')
    showConnection(f, { openai: c })            // selecting it again asks again
    expect(olderUrl(f, c)).toBe(GW)
    f.baseUrl = GW                              // “Yes”
    expect(olderUrl(f, c)).toBe('')
    expect(keyNote(f, c, 'OpenAI').confirm).toContain('gw.example')
  })

  it('mentions the server’s own key only for the saved URL', () => {
    const c = conn({ baseUrl: GW, envKeyWithheld: true })
    expect(note({}, c).text).toContain('configuration')
    expect(note({ baseUrl: 'https://b.example' }, c)).toBeNull()
  })
})

describe('importBodies', () => {
  it('drops a URL that came along with Home Assistant', () => {
    expect(importBodies({ provider: 'homeassistant', baseUrl: GW, apiKey: 'k', model: 'm' }).chat)
      .toEqual({ provider: 'homeassistant', model: 'm' })
  })

  it('takes a URL and key for a provider that has them, and tasks without either', () => {
    expect(importBodies({ provider: 'openai', baseUrl: GW, apiKey: 'k', jobEnrich: { provider: 'ollama', model: 'q', baseUrl: 'x' } }))
      .toEqual({
        chat: { provider: 'openai', model: '', baseUrl: GW, apiKey: 'k' },
        jobs: { enrich: { provider: 'ollama', model: 'q' }, organize: { provider: '', model: '' } },
      })
    expect(importBodies({ provider: 'openai' }).chat).toEqual({ provider: 'openai', model: '', baseUrl: '' })
  })
})

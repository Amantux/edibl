// The provider forms in Settings (chat, and each background-task area) edit one
// saved connection at a time: `connections[provider]` from the settings endpoints.
// Choosing a provider shows its connection; a field the user did not change is not
// sent, so saving can only change the connection on screen.

const VENDORS = ['ollama', 'openai', 'anthropic']

const savedUrl = (conn) => conn?.baseUrl || ''
const typedUrl = (form) => (form.baseUrl || '').trim()

function origin(url) {
  try { return new URL(url).origin } catch { return '' }
}

// Call when the provider changes, before anything is requested for it.
export function showConnection(form, connections) {
  form.baseUrl = savedUrl(connections?.[form.provider])
  form.apiKeySet = !!connections?.[form.provider]?.ownKey
  form.apiKey = ''
  form.clearApiKey = false
}

function edits(form, conn) {
  const out = {}
  if (!VENDORS.includes(form.provider)) return out
  if (typedUrl(form) !== savedUrl(conn)) out.baseUrl = typedUrl(form)
  if (form.apiKey) out.apiKey = form.apiKey
  if (form.clearApiKey) out.clearApiKey = true
  return out
}

// The body to save: changed fields only. A server or key always goes with the
// provider it was typed for. `extra` is an action, such as { confirmKey: true }.
export function saveBody(form, saved, conn, extra = {}) {
  const body = { ...edits(form, conn), ...extra }
  if (Object.keys(body).length || form.provider !== (saved?.provider || '')) {
    body.provider = form.provider
  }
  for (const k of ['model', 'agentId']) {
    if (k in form && form[k] !== (saved?.[k] || '')) body[k] = form[k]
  }
  return body
}

// The body to list models or test with: exactly what the form shows.
export function probeBody(form, area) {
  const body = { provider: form.provider }
  if (area) body.area = area
  if (VENDORS.includes(form.provider)) body.baseUrl = typedUrl(form)
  if (form.apiKey) body.apiKey = form.apiKey
  return body
}

// Why the saved key will not be used for what the form shows: { text, confirm } or
// null. `confirm` labels the action that accepts an earlier version's key.
export function keyNote(form, conn, label) {
  if (!conn || form.apiKey) return null
  const server = origin(typedUrl(form) || conn.defaultUrl)
  const changed = typedUrl(form) !== savedUrl(conn)
  const own = typedUrl(form) || conn.ownKey      // else a task that uses chat's
  if (changed ? own && conn.keyServer && conn.keyServer !== server : conn.keyWithheld) {
    return { text: `The saved API key is for ${conn.keyServer}, so it is not sent to `
      + `${server || 'this server'}. Enter the key for this server.` }
  }
  if (conn.keyUnconfirmed) {
    return { text: 'An API key saved by an earlier version is not used, because it was not '
      + 'recorded which provider and server it is for. Enter it again, or confirm it.',
    confirm: `Use it for ${label} at ${server}` }
  }
  if (conn.envKeyWithheld && !changed) {
    return { text: 'The server’s configuration has an API key, but it is not used for this '
      + 'URL. Enter one here if the URL needs it.' }
  }
  return null
}

// The bodies for a pasted settings string. Home Assistant has a fixed address and
// "none" has no connection, so a URL that came along with either is dropped.
export function importBodies(cfg) {
  const job = (j) => ({ provider: j?.provider || '', model: j?.model || '' })
  const chat = job(cfg)
  if (VENDORS.includes(chat.provider)) {
    chat.baseUrl = cfg.baseUrl || ''
    if (typeof cfg.apiKey === 'string' && cfg.apiKey) chat.apiKey = cfg.apiKey
  }
  return { chat, jobs: { enrich: job(cfg.jobEnrich), organize: job(cfg.jobOrganize) } }
}

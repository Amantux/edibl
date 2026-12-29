// The provider forms in Settings (chat, and each background-task area) edit one
// saved connection at a time: `connections[provider]` from the settings endpoints.
// Choosing a provider shows its connection; a field the user did not change is not
// sent, so saving can only change the connection on screen.

const VENDORS = ['ollama', 'openai', 'anthropic']

const savedUrl = (conn) => conn?.baseUrl || ''
const typedUrl = (form) => (form.baseUrl || '').trim()
const typedKey = (form) => (form.apiKey || '').trim()

function origin(url) {
  try { return new URL(url).origin } catch { return '' }
}

// Call when the provider changes, before anything is requested for it.
export function showConnection(form, connections) {
  form.baseUrl = savedUrl(connections?.[form.provider])
  form.apiKeySet = !!connections?.[form.provider]?.ownKey
  form.apiKey = ''
  form.clearApiKey = false
  form.olderUrlDone = false
}

function edits(form, conn) {
  const out = {}
  if (!VENDORS.includes(form.provider)) return out
  if (typedUrl(form) !== savedUrl(conn)) out.baseUrl = typedUrl(form)
  if (typedKey(form)) out.apiKey = typedKey(form)
  if (form.clearApiKey) out.clearApiKey = true
  return out
}

// With a key and a blank URL, the default server on screen: the server refuses the
// key if that has changed since the page was loaded.
function withDefault(body, conn) {
  if ((body.apiKey || body.confirmKey) && !body.baseUrl && conn?.defaultUrl) {
    body.defaultUrl = conn.defaultUrl
  }
  return body
}

// The body to save: changed fields only. A server or key always goes with the
// provider it was typed for, and a key with the URL on screen: another tab may have
// saved a different one since. `extra` is an action, such as { confirmKey: true }.
export function saveBody(form, saved, conn, extra = {}) {
  const body = { ...edits(form, conn), ...extra }
  if (body.apiKey || body.confirmKey) body.baseUrl = typedUrl(form)
  withDefault(body, conn)
  if (Object.keys(body).length || form.provider !== (saved?.provider || '')) {
    body.provider = form.provider
  }
  for (const k of ['model', 'agentId']) {
    if (k in form && form[k] !== (saved?.[k] || '')) body[k] = form[k]
  }
  return body
}

// The body to list models or test with: exactly what the form shows.
export function probeBody(form, conn, area) {
  const body = { provider: form.provider }
  if (area) body.area = area
  if (VENDORS.includes(form.provider)) body.baseUrl = typedUrl(form)
  if (typedKey(form)) body.apiKey = typedKey(form)
  return withDefault(body, conn)
}

// An address an earlier version saved without its provider, until the user has used
// it, typed another one, or turned it down (`form.olderUrlDone`).
export function olderUrl(form, conn) {
  return typedUrl(form) || form.olderUrlDone ? '' : conn?.olderUrl || ''
}

// Why the saved key will not be used for what the form shows: { text, confirm } or
// null. `confirm` labels the action that accepts an earlier version's key; it waits
// for the older address, which is probably where that key belongs.
export function keyNote(form, conn, label) {
  if (!conn || typedKey(form)) return null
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
    ...(olderUrl(form, conn) ? {} : { confirm: `Use it for ${label} at ${server}` }) }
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

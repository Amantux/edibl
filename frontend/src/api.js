const TOKEN_KEY = 'edibl_token'

function apiBase() {
  let p = window.location.pathname
  if (!p.endsWith('/')) p = p.slice(0, p.lastIndexOf('/') + 1)
  return p + 'api/v1'
}
export function apiUrl(path) { return apiBase() + path }
export function getToken() { return localStorage.getItem(TOKEN_KEY) }
export function setToken(t) { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY) }

async function request(method, path, body, signal) {
  const headers = {}
  const token = getToken()
  if (token) headers['Authorization'] = token
  let payload
  if (body !== undefined) { headers['Content-Type'] = 'application/json'; payload = JSON.stringify(body) }
  const res = await fetch(apiUrl(path), { method, headers, body: payload, signal })
  if (res.status === 401) { setToken(null); if (!location.hash.includes('/login')) location.hash = '#/login' }
  const ct = res.headers.get('content-type') || ''
  const data = ct.includes('application/json') ? await res.json() : await res.text()
  if (!res.ok) {
    // `status` lets a caller tell "the server said no" from "we never reached it";
    // `data` carries the parsed body so callers can branch on machine-readable
    // error codes (e.g. Review's 409 changed_since_accept).
    throw Object.assign(new Error((data && data.error) || res.statusText), { status: res.status, data })
  }
  return data
}

export const api = {
  get: (p) => request('GET', p),
  post: (p, b, signal) => request('POST', p, b, signal),
  put: (p, b) => request('PUT', p, b),
  del: (p) => request('DELETE', p),
}

// POST that consumes a newline-delimited-JSON (NDJSON) streaming response,
// invoking onEvent(obj) for each parsed line as it arrives. Used by the chat
// assistant's streaming mode. Uses fetch + a ReadableStream reader (not
// EventSource) so the Authorization header still goes out.
export async function streamPost(path, body, onEvent) {
  const headers = { 'Content-Type': 'application/json' }
  const token = getToken()
  if (token) headers['Authorization'] = token
  const res = await fetch(apiUrl(path), {
    method: 'POST', headers, body: JSON.stringify(body),
  })
  if (res.status === 401) {
    setToken(null)
    if (!location.hash.includes('/login')) location.hash = '#/login'
  }
  if (!res.ok || !res.body) {
    let msg = res.statusText
    try { const j = await res.json(); msg = (j && j.error) || msg } catch (e) { /* non-JSON */ }
    throw new Error(msg)
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  const flush = (chunk, last) => {
    buf += chunk
    let nl
    while ((nl = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, nl).trim()
      buf = buf.slice(nl + 1)
      if (line) onEvent(JSON.parse(line))
    }
    if (last && buf.trim()) onEvent(JSON.parse(buf.trim()))
  }
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    flush(decoder.decode(value, { stream: true }), false)
  }
  flush(decoder.decode(), true)
}

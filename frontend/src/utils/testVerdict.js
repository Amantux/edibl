// Maps the POST /assistant/test verdict — {configured, guard_ok, guard_reason,
// reachable, model_count, hint} — to the Settings AI form's message: {ok, text}.
// ok renders green ("Connected — N models"); not-ok renders red with the reason
// and where the fix goes. The verdict never contains an API key, and this
// function reads only the fields above, so no secret can reach a message or
// toast from it.
export function verdictMessage(v) {
  if (!v || typeof v !== 'object') {
    return { ok: false, text: '⚠️ No verdict — the server did not answer.' }
  }
  if (v.reachable) {
    const n = Number(v.model_count) || 0
    // A reachable server can still carry a hint (a server-side key not used here).
    return { ok: true, text: `✓ Connected — ${n} model(s) available.${v.hint ? ` ${v.hint}.` : ''}` }
  }
  // Most not-reachable verdicts already say what to do: a guard refusal names
  // the fix, the not-configured hint says to choose a provider, and the
  // homeassistant verdict is informational. A failed ping, though, only says
  // what happened ("ConnectError: …"), so it gets the standing check-note —
  // mirrors the myMeal test message.
  const explained = !!v.guard_reason || !v.configured || v.provider === 'homeassistant'
  const detail = v.guard_reason || v.hint || 'the provider did not answer'
  const fix = explained ? ''
    : '. Check the provider, base URL and API key above, or that the server is running.'
  return { ok: false, text: '⚠️ ' + detail + fix }
}
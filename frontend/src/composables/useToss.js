import { reactive } from 'vue'
import { api } from '../api'
import { ui } from '../ui'

// One-tap "Toss it" for a stock_out row — shared by the Dashboard's
// needs-attention rows and Stock's expiring smart-list so the two views cannot
// drift apart on the consume/unconsume contract. Whole-lot: the consume body
// carries `outcome` and NO quantity — the endpoint reads an omitted amount as
// "the whole lot" (backend/app/api/stock.py consume()). Undo keys on
// consumptionId, NOT eventId (unconsume() looks the ledger event up by it).
export function useToss() {
  // Lot ids with a consume request in flight, so views can bind :disabled and a
  // second tap cannot double-consume the same lot.
  const tossing = reactive({})

  // Pure visibility guard for a stock_out row {id, quantity, finished,
  // expiryStatus, product}. False when the lot is already finished, or when a
  // KNOWN amount is zero or less — tossing an empty lot is a no-op. Never false
  // for presence/unknown-quantity lots (quantity null): whole-lot consume still
  // applies for them.
  function canToss(s) {
    if (!s || s.finished) return false
    return !(typeof s.quantity === 'number' && s.quantity <= 0)
  }

  // Toss the whole lot, then offer Undo through the global toast. `reload` is
  // the view's list-refresh callback, invoked after a successful undo. Returns
  // {status: 'skipped'|'tossed'|'failed', ...} — 'failed' (never a throw) lets
  // the caller restore a row it removed optimistically.
  async function tossLot(s, reload) {
    if (!canToss(s) || tossing[s.id]) return { status: 'skipped' }
    tossing[s.id] = true
    try {
      // 'expired' is what the expiry-driven waste nudge counts; every other
      // row (expiring/unknown) is a plain discard.
      const res = await api.post(`/stock/${s.id}/consume`, {
        outcome: s.expiryStatus === 'expired' ? 'expired' : 'discarded',
      })
      // One-shot: the toast renderer cannot disable the action button, so this
      // flag stops a double-fire. (unconsume is idempotent server-side; the
      // flag just prevents the duplicate request.)
      let undone = false
      ui.toast(`Tossed ${s.product?.name || 'item'}`, {
        action: {
          label: 'Undo',
          run: async () => {
            if (undone) return
            undone = true
            try {
              await api.post(`/stock/${s.id}/unconsume`, { consumptionId: res.consumptionId })
              ui.success('Undone.')
              await reload?.()
            } catch (e) {
              ui.error(e.message || 'Undo failed.')
            }
          },
        },
      })
      return { status: 'tossed', response: res }
    } catch (e) {
      ui.error(e.message || 'Could not toss this item.')
      return { status: 'failed', error: e }
    } finally {
      delete tossing[s.id]
    }
  }

  return { tossing, canToss, tossLot }
}
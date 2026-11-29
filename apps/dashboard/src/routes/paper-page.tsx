import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { PageShell } from '@/components/ui/page-shell'

interface PaperAccount {
  source: 'postgresql'
  cash: string
  initial_cash: string
  last_account_update_at: string
  positions: { instrument_id: string; quantity: string; entry_price: string }[]
  recent_orders: {
    order_id: string
    side: string
    instrument_id: string
    quantity: string
    status: string
    avg_fill_price: string | null
  }[]
}

const failures: Record<number, string> = {
  401: 'Chiave API non riconosciuta.',
  403: 'La chiave non ha il permesso di leggere il conto paper.',
  404: 'La modalità paper non è abilitata su questa API.',
  503: 'Conto paper non disponibile o non riconciliato.',
}

const border = 'rounded-lg border border-border bg-card p-4'

export default function PaperPage() {
  const input = useRef<HTMLInputElement>(null)
  const inFlight = useRef<AbortController | null>(null)
  const [account, setAccount] = useState<PaperAccount | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => () => inFlight.current?.abort(), [])

  async function load(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!input.current || inFlight.current) return
    const key = input.current.value.trim()
    input.current.value = ''
    if (!key) return
    setError(null)
    setAccount(null)
    setBusy(true)
    const controller = new AbortController()
    inFlight.current = controller
    try {
      const response = await fetch('/api/v1/paper/account', {
        headers: { 'X-API-Key': key },
        credentials: 'omit',
        redirect: 'error',
        cache: 'no-store',
        signal: controller.signal,
      })
      if (response.ok) {
        const snapshot = await response.json() as PaperAccount
        if (!controller.signal.aborted) setAccount(snapshot)
      } else {
        setError(failures[response.status] ?? 'Impossibile leggere il conto paper.')
      }
    } catch {
      if (!controller.signal.aborted) setError('Impossibile leggere il conto paper.')
    } finally {
      inFlight.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  return (
    <PageShell title="Conto paper" description="Stato del conto simulato. Nessun ordine reale.">
      <form onSubmit={load} autoComplete="off" className={`${border} flex flex-wrap items-end gap-3`}>
        <label className="flex flex-col gap-1 text-sm">
          Chiave API in sola lettura
          <input ref={input} type="password" autoComplete="off" required
            className="rounded-md border border-border bg-background px-3 py-2" />
        </label>
        <button type="submit" disabled={busy}
          className="rounded-md border border-border px-3 py-2 text-sm disabled:opacity-50">
          {busy ? 'Lettura…' : 'Carica conto'}
        </button>
        <span className="text-sm text-muted-foreground">La pagina non conserva la chiave.</span>
      </form>
      {error && <p role="alert" className="text-sm text-red-500">{error}</p>}
      {account && (
        <>
          <section className={border} aria-label="Liquidità paper">
            <h2 className="text-lg font-semibold">Liquidità</h2>
            <p className="mt-1 font-mono">{account.cash} USD</p>
            <p className="text-sm text-muted-foreground">Capitale iniziale: {account.initial_cash} USD</p>
            <p className="text-sm text-muted-foreground">Ultima variazione del conto: {account.last_account_update_at}</p>
          </section>
          <section className={`${border} overflow-x-auto`} aria-label="Posizioni paper">
            <h2 className="text-lg font-semibold">Posizioni</h2>
            {account.positions.length === 0 ? <p>Nessuna posizione aperta.</p> : (
              <table className="mt-2 w-full text-left text-sm">
                <thead><tr><th>Strumento</th><th>Quantità</th><th>Prezzo medio di carico (USD)</th></tr></thead>
                <tbody>{account.positions.map((position) => (
                  <tr key={position.instrument_id}>
                    <td>{position.instrument_id}</td><td>{position.quantity}</td><td>{position.entry_price}</td>
                  </tr>
                ))}</tbody>
              </table>
            )}
          </section>
          <section className={`${border} overflow-x-auto`} aria-label="Ordini paper">
            <h2 className="text-lg font-semibold">Ultimi ordini simulati</h2>
            {account.recent_orders.length === 0 ? <p>Nessun ordine.</p> : (
              <table className="mt-2 w-full text-left text-sm">
                <thead><tr><th>Strumento</th><th>Lato</th><th>Quantità</th><th>Stato</th><th>Fill (USD)</th></tr></thead>
                <tbody>{account.recent_orders.map((order) => (
                  <tr key={order.order_id}>
                    <td>{order.instrument_id}</td><td>{order.side}</td><td>{order.quantity}</td>
                    <td>{order.status}</td><td>{order.avg_fill_price ?? '—'}</td>
                  </tr>
                ))}</tbody>
              </table>
            )}
          </section>
        </>
      )}
    </PageShell>
  )
}

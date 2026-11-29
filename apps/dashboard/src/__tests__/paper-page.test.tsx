import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import PaperPage from '@/routes/paper-page'

const snapshot = {
  source: 'postgresql',
  cash: '99799.90000000',
  initial_cash: '100000.00000000',
  last_account_update_at: '2026-11-27T12:00:00+00:00',
  positions: [{ instrument_id: 'SPY', quantity: '2.00000000', entry_price: '100.05000000' }],
  recent_orders: [{ order_id: 'order-fixture', side: 'buy', instrument_id: 'SPY',
    quantity: '2.00000000', status: 'filled', avg_fill_price: '100.05000000' }],
}

async function requestAccount(key: string) {
  const user = userEvent.setup()
  const input = screen.getByLabelText('Chiave API in sola lettura')
  await user.type(input, key)
  await user.click(screen.getByRole('button', { name: 'Carica conto' }))
  expect(input).toHaveValue('')
}

afterEach(() => vi.unstubAllGlobals())

describe('PaperPage', () => {
  it('reads and renders ledger state without retaining the key', async () => {
    const fetcher = vi.fn().mockResolvedValue(Response.json(snapshot))
    const persistLocal = vi.fn()
    const persistSession = vi.fn()
    vi.stubGlobal('fetch', fetcher)
    vi.stubGlobal('localStorage', { setItem: persistLocal })
    vi.stubGlobal('sessionStorage', { setItem: persistSession })
    render(<PaperPage />)
    expect(fetcher).not.toHaveBeenCalled()
    await requestAccount('fixture-viewer')
    expect(await screen.findByText('99799.90000000 USD')).toBeInTheDocument()
    expect(screen.getAllByText('SPY')).toHaveLength(2)
    expect(screen.getByText('filled')).toBeInTheDocument()
    expect(fetcher).toHaveBeenCalledExactlyOnceWith('/api/v1/paper/account', expect.objectContaining({
      headers: { 'X-API-Key': 'fixture-viewer' },
      credentials: 'omit', cache: 'no-store', redirect: 'error',
    }))
    expect(persistLocal).not.toHaveBeenCalled()
    expect(persistSession).not.toHaveBeenCalled()
  })

  it('clears a previous account snapshot when a subsequent read is unavailable', async () => {
    const fetcher = vi.fn()
      .mockResolvedValueOnce(Response.json(snapshot))
      .mockResolvedValueOnce(Response.json({ detail: 'unavailable' }, { status: 503 }))
    vi.stubGlobal('fetch', fetcher)
    render(<PaperPage />)
    await requestAccount('fixture-viewer')
    expect(await screen.findByText('99799.90000000 USD')).toBeInTheDocument()
    await requestAccount('fixture-viewer')
    expect(await screen.findByRole('alert')).toHaveTextContent('non disponibile o non riconciliato')
    expect(screen.queryByText('99799.90000000 USD')).not.toBeInTheDocument()
  })
})

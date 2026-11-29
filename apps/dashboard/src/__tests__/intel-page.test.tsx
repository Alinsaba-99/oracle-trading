import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import IntelPage from '@/routes/intel-page'

const health = { status: 'ok', components: { nats_monitor: 'ok', questdb_raw: 'ok' }, questdb: { raw_events: 12, signals: 2, triage_results: 8 }, shadow_log: { decisions: 3, path: 'decisions.jsonl' } }
const funnel = { window: '24h', post_dedup: { EMITTED: 2, NO_ENTITY: 1 }, attention: ['NO_ENTITY'], questdb: [], error: null }
const signals = { items: [{ signal_id: 's1', cluster_id: 'c1', event_type: 'TEST_EVENT', verify_state: 'CORROBORATED', verify_score: 75, novelty_score: 1, quote_synthetic: true, assets: [{ ticker: 'ES', expected_sign: -1, edge_weight: 0.8, session_state: 'RTH' }] }], error: null }
const markout = { status: 'ok', report: { summary: { 'TEST_EVENT|CORROBORATED|15m': { n: 2, measured: 1, gross_mean: 0.01, net_mean: 0, hit_rate: 1 } } } }

afterEach(() => vi.unstubAllGlobals())

describe('IntelPage', () => {
  it('loads health, funnel, signals and markout without persisting credentials', async () => {
    const fetcher = vi.fn().mockImplementation((url: string) => {
      if (url.includes('/health')) return Promise.resolve(Response.json(health))
      if (url.includes('/funnel')) return Promise.resolve(Response.json(funnel))
      if (url.includes('/signals')) return Promise.resolve(Response.json(signals))
      return Promise.resolve(Response.json(markout))
    })
    vi.stubGlobal('fetch', fetcher)
    render(<IntelPage />)
    expect(await screen.findByText('Intel Bridge')).toBeInTheDocument()
    expect(await screen.findByText('questdb_raw')).toBeInTheDocument()
    expect(screen.getByText('SYNTHETIC QUOTES')).toBeInTheDocument()
    expect(fetcher).toHaveBeenCalledTimes(4)
    expect(fetcher.mock.calls.every(([, init]) => (init as RequestInit).cache === 'no-store')).toBe(true)
  })

  it('switches to markout and gates tabs from the real response shape', async () => {
    const fetcher = vi.fn().mockImplementation(() => Promise.resolve(Response.json(markout)))
    vi.stubGlobal('fetch', fetcher)
    render(<IntelPage />)
    await waitFor(() => expect(screen.getByText('Markout Lab')).toBeInTheDocument())
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: 'Markout Lab' }))
    expect(await screen.findByText('TEST_EVENT|CORROBORATED|15m')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Gates & Ladder' }))
    expect(screen.getByText(/Shadow · active · m=1\.0/)).toBeInTheDocument()
  })
})

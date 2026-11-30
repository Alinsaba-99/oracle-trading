import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import IntelPage from '@/routes/intel-page'
import { request } from '@/lib/api'

const health = { status: 'ok', components: { nats_monitor: 'ok', questdb_raw: 'ok' }, questdb: { raw_events: 12, signals: 2, triage_results: 8 }, intel_shadow: { decisions: 3, quarantine: { count: 1 } } }
const funnel = { window: '24h', post_dedup: { ACCEPTED_ENTRY: 2, DEFERRED_QUOTE: 1 }, attention: ['QUARANTINE'], questdb: [], quarantine_count: 1, error: null }
const signals = { items: [{ signal_id: 's1', revision: 1, cluster_id: 'c1', event_type: 'TEST_EVENT', verify_state: 'CORROBORATED', verify_score: 75, novelty_score: 1, quote_synthetic: true, assets: [{ ticker: 'ES', expected_sign: -1, edge_weight: 0.8, session_state: 'RTH' }] }], error: null }
const lane = 'TEST_EVENT|CORROBORATED|15m'
const emptyStats = { n: 0, measured: 0, candidate_rows: 2, eligible: 0, gross_mean: null, net_mean: null, hit_rate: null }
const markout = { status: 'study_only', report: {
  total_measured: 1,
  survivorship_bias_status: 'UNVERIFIED_OBSERVED_BASKET_ONLY',
  study: { summary: { [lane]: { n: 1, measured: 1, candidate_rows: 2, eligible: 2, gross_mean: 0.01, net_mean: 0, hit_rate: 1 } } },
  executable: { summary: { [lane]: emptyStats } },
} }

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
    expect(screen.getByText('QUARANTINE 1')).toBeInTheDocument()
    expect(screen.getByText('POSTGRESQL')).toBeInTheDocument()
    expect(fetcher).toHaveBeenCalledTimes(4)
    expect(fetcher.mock.calls.every(([, init]) => (init as RequestInit).cache === 'no-store')).toBe(true)
  })

  it('applies and clears the in-memory key only for Intel requests', async () => {
    const fetcher = vi.fn().mockImplementation(() => Promise.resolve(Response.json({})))
    vi.stubGlobal('fetch', fetcher)
    render(<IntelPage />)
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(4))
    const user = userEvent.setup()
    await user.type(screen.getByLabelText('Intel read-only API key'), 'fixture-intel-only')
    await user.click(screen.getByRole('button', { name: 'Use key' }))
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(8))
    expect((fetcher.mock.lastCall?.[1] as RequestInit).headers).toMatchObject({ 'X-API-Key': 'fixture-intel-only' })
    await request('/trades')
    expect((fetcher.mock.lastCall?.[1] as RequestInit).headers).not.toHaveProperty('X-API-Key')
    await user.click(screen.getByRole('button', { name: 'Clear' }))
    await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(13))
    expect((fetcher.mock.lastCall?.[1] as RequestInit).headers).not.toHaveProperty('X-API-Key')
  })

  it('does not present unavailable metrics as zero or as real quotes', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string) => {
      if (url.includes('/health')) return Promise.resolve(Response.json({ ...health, status: 'degraded', intel_shadow: { decisions: null, quarantine: { count: null } } }))
      if (url.includes('/funnel')) return Promise.resolve(Response.json({ ...funnel, post_dedup: null, questdb: null }))
      return Promise.resolve(Response.json({ items: [] }))
    }))
    render(<IntelPage />)
    expect(await screen.findByText('WATCHDOG degraded')).toBeInTheDocument()
    expect(screen.getByText('QUARANTINE —')).toBeInTheDocument()
    expect(screen.getByText('QUOTE PROVENANCE UNKNOWN / MIXED')).toBeInTheDocument()
  })

  it('switches to markout and gates tabs from the real response shape', async () => {
    vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string) => {
      if (url.includes('/health')) return Promise.resolve(Response.json(health))
      if (url.includes('/funnel')) return Promise.resolve(Response.json(funnel))
      if (url.includes('/signals')) return Promise.resolve(Response.json(signals))
      return Promise.resolve(Response.json(markout))
    }))
    render(<IntelPage />)
    await waitFor(() => expect(screen.getByText('QUARANTINE 1')).toBeInTheDocument())
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: 'Markout Lab' }))
    const study = await screen.findByRole('table', { name: 'Study · publication' })
    expect(study).toHaveTextContent(lane)
    expect(study).toHaveTextContent('1 / 2')
    const executable = screen.getByRole('table', { name: 'Executable · after decision' })
    expect(executable).toHaveTextContent('0 / 2')
    expect(executable).toHaveTextContent('—')
    expect(screen.getByText('Observed basket only; survivorship bias unverified.')).toBeInTheDocument()
    expect(screen.getByText('Study only; no executable markouts measured.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Gates & Ladder' }))
    expect(screen.getByText(/Passive observation · m=1\.0/)).toBeInTheDocument()
    expect(screen.getAllByText('REJECTED')).toHaveLength(2)
  })
})

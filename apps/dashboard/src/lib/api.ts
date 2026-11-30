/** Fetch wrapper for API calls.

The frontend keeps the optional read-only key in React memory only. It is never
written to localStorage/sessionStorage and every request is no-store/omit-credentials.
*/
const BASE = '/api/v1'

let intelApiKey: string | undefined

export function setIntelApiKey(key: string | undefined): void { intelApiKey = key?.trim() || undefined }

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    credentials: 'omit',
    redirect: 'error',
    cache: 'no-store',
    headers: {
      'Content-Type': 'application/json',
      ...(path.startsWith('/intel/') && intelApiKey ? { 'X-API-Key': intelApiKey } : {}),
      ...init?.headers,
    },
  })
  if (!res.ok) {
    const text = await res.text().catch(() => 'Unknown error')
    throw new Error(`${res.status} ${res.statusText}: ${text}`)
  }
  return res.json() as Promise<T>
}

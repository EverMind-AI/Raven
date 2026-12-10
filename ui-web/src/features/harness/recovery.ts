import { only } from '../../lib/persist'

type Observation = { id: string; at: number; status: string }
const observed = only<Observation>('harness-observed', 1)
const pendingKey = 'raven.harness.signin.return'
export const signedInKey = 'raven.signin.completed'
const harness = /^tui:harness-[0-9a-f]{32}$/

export function observe(id: string, status: string) {
  observed.write({ id, at: Date.now(), status })
}

export function lastObservation(id?: string | null) {
  const last = observed.read()
  return last?.id === id ? last : null
}

export function noteExpiry(id?: string | null) {
  if (!id || !harness.test(id)) return null
  try { localStorage.setItem(pendingKey, JSON.stringify({ id, at: Date.now() })) } catch { /* storage unavailable */ }
}

export function returnAfterSignin() {
  try {
    if (!sessionStorage.getItem(signedInKey)) return null
    sessionStorage.removeItem(signedInKey)
    const row = JSON.parse(localStorage.getItem(pendingKey) || 'null')
    localStorage.removeItem(pendingKey)
    return row && harness.test(row.id) && Date.now() - row.at < 30 * 60_000 ? String(row.id) : null
  } catch { return null }
}


// A run link also survives a reload between receiving the job ID and opening
// its transcript. Consume it after navigation so later chats keep their own URL.
export function linkedRun() {
  const id = new URL(location.href).searchParams.get('harness')
  return id && /^[0-9a-f]{32}$/.test(id) ? id : null
}

export function setLinkedRun(id: string | null) {
  const url = new URL(location.href)
  if (id) url.searchParams.set('harness', id)
  else url.searchParams.delete('harness')
  history.replaceState(history.state, '', url)
}

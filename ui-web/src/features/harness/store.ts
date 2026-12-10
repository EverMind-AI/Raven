/* Poll only while the workbench is open; detach stale requests on navigation. */
import { useEffect, useState } from 'react'

import { history } from './source'

import type { HarnessListResult } from './types'

export function useHistory(active: boolean, revision: number) {
  const [data, setData] = useState<HarnessListResult | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    if (!active) return
    let disposed = false
    let timer: ReturnType<typeof setTimeout> | undefined
    async function refresh() {
      let delay = 3000
      try {
        const result = await history()
        if (!result.runs.some(run => !['done', 'failed', 'stopped', 'paused'].includes(run.phase))) delay = 15000
        if (!disposed) { setData(result); setError('') }
      } catch (e) {
        if (!disposed) setError(String(e))
      } finally {
        if (!disposed) timer = setTimeout(() => void refresh(), delay)
      }
    }
    void refresh()
    return () => { disposed = true; clearTimeout(timer) }
  }, [active, revision])
  return { data, error }
}

import { useEffect, useState } from 'react'
import { api, ApiError, errorMessage } from './api'
import type { Run, RunOutcome } from './contracts'

function readRun(trip: string) {
  try { return localStorage.getItem('traveller-active-run:' + trip) } catch { return null }
}

export function useRun(trip: string) {
  const [id, setId] = useState(() => readRun(trip))
  const [run, setRun] = useState<Run | null>(null)
  const [connection, setConnection] = useState('')
  const [attempt, setAttempt] = useState(0)

  function select(next: Run | null) {
    setId(next?.id ?? null)
    setRun(next)
    setConnection('')
    try {
      if (next) localStorage.setItem('traveller-active-run:' + trip, next.id)
      else localStorage.removeItem('traveller-active-run:' + trip)
    } catch { /* Browser storage is optional. */ }
  }

  useEffect(() => {
    if (!id) return
    const controller = new AbortController()
    let source: EventSource | undefined
    let terminal = false
    let restoring = false
    const recover = async () => {
      if (terminal || restoring || controller.signal.aborted) return
      restoring = true
      try {
        const current = await api.run(trip, id, controller.signal)
        if (controller.signal.aborted || terminal) return
        setRun(old => old?.id === id && old.stages.length > current.stages.length
          ? { ...current, stages: old.stages } : current)
        terminal = current.status === 'failed' || current.status === 'completed'
        if (terminal) { source?.close(); setConnection('') }
      } catch (error) {
        if (controller.signal.aborted) return
        setConnection(errorMessage(error))
        if (error instanceof ApiError && error.status === 404) {
          terminal = true
          source?.close()
          setRun({ id, status: 'failed', stages: [], outcome: { status: 'unavailable', detail: 'This generation run is no longer available.' } })
        }
      } finally { restoring = false }
    }
    const open = async () => {
      await recover()
      if (terminal || controller.signal.aborted) return
      source = api.events(trip, id)
      source.onopen = () => setConnection('')
      source.onerror = () => { setConnection('Connection interrupted. Reconnecting…'); void recover() }
      source.addEventListener('stage', event => {
        try {
          const { stage } = JSON.parse((event as MessageEvent<string>).data) as { stage: string }
          setRun(old => {
            const stages = old?.id === id ? old.stages : []
            const index = Number((event as MessageEvent<string>).lastEventId)
            return { id, status: 'running', outcome: null, stages: index > 0 && index <= stages.length ? stages : [...stages, stage] }
          })
        } catch { void recover() }
      })
      for (const status of ['completed', 'failed'] as const) {
        source.addEventListener(status, event => {
          try {
            const outcome = JSON.parse((event as MessageEvent<string>).data) as RunOutcome
            terminal = true; source?.close(); setConnection('')
            setRun(old => ({ id, status, stages: old?.stages ?? [], outcome }))
          } catch { void recover() }
        })
      }
    }
    void open()
    return () => { controller.abort(); source?.close() }
  }, [trip, id, attempt])

  return { id, run, connection, select, retry: () => setAttempt(value => value + 1) }
}

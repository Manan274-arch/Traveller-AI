import { useEffect, useState } from 'react'
import { api } from '../api'
import type { VersionSummary } from '../contracts'
import { Loading, Notice } from '../ui'
import { workspaceError } from './workspaceData'
import { WorkspaceForm } from './WorkspaceForm'

const created = new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata' })
export function TripHistory({ id, current, viewed, view, restore, busy }: {
  id: string; current: number; viewed?: number; view: (version?: number) => void; restore: (version: number) => Promise<void>; busy: boolean
}) {
  const [open, setOpen] = useState(false)
  const [list, setList] = useState<VersionSummary[]>([])
  const [loaded, setLoaded] = useState(false)
  const [more, setMore] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [choice, setChoice] = useState<number>()
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    api.history(id, 0, controller.signal).then(items => {
      if (controller.signal.aborted) return
      setList(items); setMore(items.length === 20); setLoaded(true); setError('')
    }).catch(failure => { if (!controller.signal.aborted) setError(workspaceError(failure)) })
    return () => controller.abort()
  }, [id, current, open, revision])
  async function loadMore() {
    setLoadingMore(true)
    try {
      const items = await api.history(id, list.length)
      setList(previous => [...new Map([...previous, ...items].map(item => [item.version, item])).values()])
      setMore(items.length === 20)
    } catch (failure) { setError(workspaceError(failure)) }
    finally { setLoadingMore(false) }
  }
  return <details className="panel workspace-tool" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Trip history</summary>
    <div className="workspace-tool-content">
      {!loaded && !error && <Loading>Loading saved versions…</Loading>}
      {error && <Notice>{error} <button className="text-button" onClick={() => setRevision(n => n + 1)}>Retry</button></Notice>}
      {loaded && !list.length && !error && <p>No saved versions found.</p>}
      <ul className="version-list">{list.map(item => <li key={item.version}>
        <div><strong>Version {item.version}</strong><span>{item.version === current ? 'Current · ' : ''}{created.format(new Date(item.created_at)) + ' IST'}</span></div>
        {item.version !== current && <div className="version-actions">
          <button className="button secondary compact" disabled={busy || viewed === item.version}
            onClick={() => view(item.version)}>View version {item.version}</button>
          <button className="text-button" disabled={busy} onClick={() => setChoice(item.version)}>Restore version {item.version}</button>
        </div>}
      </li>)}</ul>
      {more && <button className="text-button" disabled={loadingMore} onClick={() => void loadMore()}>{loadingMore ? 'Loading…' : 'Load older versions'}</button>}
      {choice != null && choice < current && <div className="restore-choice">
        <h3>Restore version {choice}?</h3>
        <p>This makes a new current version from the selected itinerary. All existing versions remain in your history.</p>
        <WorkspaceForm busy={busy} label="Confirm restoration" success="Itinerary restored." submit={async () => {
          await restore(choice)
          setChoice(undefined)
        }}><button type="button" className="text-button" onClick={() => setChoice(undefined)}>Cancel</button></WorkspaceForm>
      </div>}
    </div>
  </details>
}

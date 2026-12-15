import { useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Notice } from '../ui'
import { workspaceError } from './workspaceData'

export const Mark = () => <span className="required-mark" aria-hidden="true"> *</span>

export function WorkspaceForm({ children, submit, label, success, busy }: {
  children: ReactNode; submit: () => Promise<void>; label: string; success: string; busy: boolean
}) {
  const [state, setState] = useState<{ error: boolean; text: string }>()
  const [saving, setSaving] = useState(false)
  const lock = useRef(false)
  async function save(event: FormEvent) {
    event.preventDefault()
    if (lock.current || busy) return
    lock.current = true
    setSaving(true); setState(undefined)
    try { await submit(); setState({ error: false, text: success }) }
    catch (error) { setState({ error: true, text: workspaceError(error) }) }
    finally { setSaving(false); lock.current = false }
  }
  return <form className="workspace-form" onSubmit={save}>
    <fieldset disabled={busy || saving} className="field-grid">{children}</fieldset>
    {state && (state.error ? <Notice>{state.text}</Notice> : <p className="success-feedback" role="status">{state.text}</p>)}
    <button className="button primary" disabled={busy || saving}>{saving ? 'Saving…' : label}</button>
  </form>
}

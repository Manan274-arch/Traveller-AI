import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import type { Message, Turn } from '../contracts'
import { Loading, Notice } from '../ui'
import { workspaceError } from './workspaceData'
import { Mark } from './WorkspaceForm'

function clarification(turn: Turn) {
  const issue = turn.rejected.find(item => item.stage === 'provider' || item.reason.includes('quota'))
  if (issue?.reason.includes('quota') || issue?.reason === 'rate_limited') return 'The assistant has reached its usage limit. Try again later.'
  if (turn.status === 'provider_unavailable') return 'The assistant is temporarily unavailable. Your message is still here.'
  if (turn.status === 'clarification_required') return 'Please clarify before a change can be saved.'
  return ''
}

export function TripAssistant({ id, send, busy }: { id: string; send: (text: string) => Promise<Turn>; busy: boolean }) {
  const [open, setOpen] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [messages, setMessages] = useState<Pick<Message, 'id' | 'role' | 'text'>[]>([])
  const [text, setText] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [historyError, setHistoryError] = useState('')
  const [revision, setRevision] = useState(0)
  const [review, setReview] = useState(false)
  const [sending, setSending] = useState(false)
  const lock = useRef(false)
  const log = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open || loaded) return
    const controller = new AbortController()
    async function load() {
      try {
        const history: Message[] = []
        for (let offset = 0; ; offset += 100) {
          const batch = await api.messages(id, offset, controller.signal)
          history.push(...batch)
          if (batch.length < 100) break
        }
        if (!controller.signal.aborted) { setMessages(history); setLoaded(true) }
      } catch (failure) {
        if (!controller.signal.aborted) setHistoryError(workspaceError(failure))
      }
    }
    void load()
    return () => controller.abort()
  }, [id, open, loaded, revision])

  useEffect(() => { if (log.current) log.current.scrollTop = log.current.scrollHeight }, [messages, open])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const message = text.trim()
    if (lock.current || busy || !message) return
    lock.current = true
    setSending(true); setError(''); setNotice('')
    try {
      const reply = await send(message)
      setMessages(previous => [...previous, { id: crypto.randomUUID(), role: 'user', text: message },
        { id: crypto.randomUUID(), role: 'assistant', text: reply.reply }])
      if (reply.status !== 'provider_unavailable') setText('')
      setReview(reply.status === 'confirmation_required')
      const needsHelp = clarification(reply)
      if (needsHelp) setError(needsHelp)
      else if (reply.status === 'unchanged') setNotice('Your itinerary is unchanged.')
    } catch (failure) { setError(workspaceError(failure)) }
    finally { lock.current = false; setSending(false) }
  }

  return <details className="panel workspace-tool" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Trip assistant</summary>
    <div className="workspace-tool-content">
      <p className="small-note">Ask about your stay, itinerary or budget, or request a change such as replacing a visit with an existing alternative.</p>
      {!loaded && !historyError && <Loading>Loading conversation…</Loading>}
      {historyError && <Notice>{historyError} <button className="text-button" onClick={() => { setHistoryError(''); setRevision(n => n + 1) }}>Try again</button></Notice>}
      <div className="conversation-log assistant-log" role="log" aria-label="Trip assistant conversation" ref={log}>
        {loaded && !messages.length && <p className="small-note">No messages yet.</p>}
        {messages.map(message => <article className={'message ' + message.role} key={message.id}>
          <strong>{message.role === 'assistant' ? 'Traveller AI' : 'You'}</strong><p>{message.text}</p>
        </article>)}
      </div>
      {review && <p className="missing">Review and confirm your changed trip details before generating again. <Link className="text-button" to={'/trips/' + id + '?mode=guided'}>Review trip details</Link></p>}
      {error && <Notice>{error}</Notice>}
      {notice && <p className="success-feedback" role="status">{notice}</p>}
      <form onSubmit={submit} className="assistant-form">
        <label className="field">Ask or request a change<Mark /><textarea required maxLength={1200} value={text} onChange={e => setText(e.target.value)}
          placeholder="e.g. Replace Hawa Mahal with Jantar Mantar on Day 2" /></label>
        <button className="button primary" disabled={!loaded || busy || sending || !text.trim()}>{sending ? 'Sending…' : 'Send message'}</button>
      </form>
    </div>
  </details>
}

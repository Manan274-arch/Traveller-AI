import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ArrowLeft, ArrowRight, Check, CircleCheck, Compass, MapPin, PencilLine, Send, Sparkles } from 'lucide-react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { api, ApiError, errorMessage } from './api'
import type { ItineraryResult, Message, Requirements, RequirementsPatch, Trip, Turn } from './contracts'
import type { DiscoveryLaunch } from './Landing'
import { RequirementsEditor } from './RequirementsEditor'
import { Loading, Notice } from './ui'
import { useRun } from './useRun'

const stageLabels: Record<string, string> = {
  requirements_validation: 'Checking trip requirements',
  location_verification: 'Verifying locations',
  research: 'Researching your destination',
  candidate_selection: 'Selecting suitable places',
  itinerary_composition: 'Building your itinerary',
  budget_calculation: 'Calculating your budget',
  routing_and_scheduling: 'Planning routes and schedules',
  validation: 'Checking your itinerary',
  persistence: 'Saving your itinerary',
}
const budgetScope = 'Your group budget covers accommodation, transportation and food. Attraction tickets, paid activities, shopping and personal expenses are separate.'
const label = (value: string) => value.replace(/^requirements\./, '').replaceAll('.', ' · ').replaceAll('_', ' ')
const human = (value: string) => label(value).replace(/^./, char => char.toUpperCase())
const currency = (value: string) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 }).format(Number(value))

function missingFields(r: Requirements) {
  return [
    !r.origin && 'Origin', r.duration_days == null && 'Trip duration', !r.travel_dates && 'Travel dates',
    r.travellers == null && 'Number of travellers', !r.budget && 'Group budget',
    r.transport?.return_required == null && 'Whether return travel is needed', r.existing_bookings == null && 'Existing bookings',
  ].filter(Boolean) as string[]
}

function dateText(r: Requirements) {
  const dates = r.travel_dates
  if (!dates) return 'Not supplied'
  if (dates.precision === 'exact') return dates.start_date
  if (dates.precision === 'month') return new Intl.DateTimeFormat('en-IN', { month: 'long', year: 'numeric' }).format(new Date(dates.year, dates.month - 1, 1))
  return dates.earliest_start + ' to ' + dates.latest_start + ' (start window)'
}

function Summary({ r }: { r: Requirements }) {
  const mode = (m: NonNullable<Requirements['transport']>['intercity'], key: 'outbound' | 'return') => m?.[key]
    ? human(m[key].mode) + ' · ' + human(m[key].strength) : 'No preference supplied'
  const rows = [
    ['Destination', r.destination], ['Origin', r.origin ?? 'Not supplied'], ['Dates', dateText(r)],
    ['Duration', r.duration_days ? r.duration_days + ' days' : 'Not supplied'],
    ['Travellers', r.travellers ? String(r.travellers) : 'Not supplied'],
    ['Group budget', r.budget ? currency(r.budget.amount) : 'Not supplied'],
    ['Outbound travel', mode(r.transport?.intercity ?? null, 'outbound')],
    ['Return travel', r.transport?.return_required === false ? 'One-way trip' : r.transport?.return_required === true ? mode(r.transport.intercity, 'return') : 'Not supplied'],
    ['Local transport', r.transport?.local_modes?.map(human).join(', ') || 'Optional'],
    ['Accommodation', [r.accommodation?.category, r.accommodation?.room_type].filter(Boolean).map(v => human(String(v))).join(' · ') || 'Optional'],
    ['Rooms and nights', r.accommodation?.room_count != null || r.accommodation?.stay_nights != null
      ? (r.accommodation?.room_count ?? 'Unspecified') + ' rooms · ' + (r.accommodation?.stay_nights ?? 'Unspecified') + ' nights' : 'Optional'],
    ['Vehicle', r.transport?.vehicle ? [r.transport.vehicle.fuel_type && human(r.transport.vehicle.fuel_type),
      r.transport.vehicle.use_locally != null && (r.transport.vehicle.use_locally ? 'Use locally' : 'Intercity only'),
      r.transport.vehicle.mileage_km_per_litre && r.transport.vehicle.mileage_km_per_litre + ' km/L',
      r.transport.vehicle.fuel_price_inr_per_litre && currency(r.transport.vehicle.fuel_price_inr_per_litre) + '/L'].filter(Boolean).join(' · ') || 'Details supplied' : 'Optional'],
    ['Interests', r.preferences.interests.join(', ') || 'Optional'],
    ['Pace', r.preferences.pace ? human(r.preferences.pace) : 'Optional'],
    ['Existing bookings', r.existing_bookings?.length ? r.existing_bookings.map(b => b.label).join(', ') : r.existing_bookings ? 'None declared' : 'Not supplied'],
    ['Hard constraints', r.hard_constraints.join(', ') || 'None supplied'],
  ]
  return <><dl className="summary-list">{rows.map(([title, value]) => <div key={title}><dt>{title}</dt><dd>{value}</dd></div>)}</dl>
    <p className="small-note">{r.budget?.reserve_rate == null ? 'Budget estimation defaults to a 10% contingency if none is supplied.' : 'Contingency: ' + (Number(r.budget.reserve_rate) * 100).toLocaleString('en-IN', {maximumFractionDigits: 2}) + '%.'}</p>
    <p className="small-note">{budgetScope}</p></>
}

export function Discovery() {
  const { id = '' } = useParams()
  const location = useLocation()
  const navigate = useNavigate()
  const guided = new URLSearchParams(location.search).get('mode') === 'guided'
  function chooseMode(mode: 'guided' | 'chat') {
    void navigate({ pathname: location.pathname, search: mode === 'guided' ? '?mode=guided' : '' }, { replace: true })
  }
  const [launch] = useState(location.state as DiscoveryLaunch | null)
  const [trip, setTrip] = useState<Trip>()
  const [messages, setMessages] = useState<Message[]>([])
  const [text, setText] = useState(launch?.unsent ?? '')
  const [turn, setTurn] = useState<Turn | undefined>(launch?.initialTurn)
  const [error, setError] = useState(launch?.launchError ?? '')
  const [loadError, setLoadError] = useState('')
  const [historyError, setHistoryError] = useState('')
  const [historyReady, setHistoryReady] = useState(false)
  const [busy, setBusy] = useState('')
  const [edit, setEdit] = useState(false)
  const [review, setReview] = useState(false)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState<ItineraryResult | null>(null)
  const [resultError, setResultError] = useState('')
  const [itineraryChecked, setItineraryChecked] = useState(false)
  const lock = useRef(false)
  const log = useRef<HTMLDivElement>(null)
  const { id: runId, run, connection, select, retry } = useRun(id)

  useEffect(() => {
    // The landing page already performed the mutation; route state is only a UI handoff.
    if (location.state) void navigate({ pathname: location.pathname, search: location.search }, { replace: true, state: null })
  }, [location.pathname, location.search, location.state, navigate])

  useEffect(() => {
    const controller = new AbortController()
    const load = async () => {
      setHistoryReady(false)
      setHistoryError('')
      try {
        const current = await api.trip(id, controller.signal)
        if (controller.signal.aborted) return
        setTrip(current); setLoadError('')
      } catch (err) {
        if (!controller.signal.aborted) setLoadError(errorMessage(err))
        return
      }
      try {
        const all: Message[] = []
        for (let offset = 0; ; offset += 100) {
          const batch = await api.messages(id, offset, controller.signal)
          all.push(...batch)
          if (batch.length < 100) break
        }
        if (!controller.signal.aborted) setMessages(all)
      } catch (err) {
        if (!controller.signal.aborted) {
          setHistoryError(errorMessage(err))
          if (launch?.initialText && launch.initialTurn) {
            const initial = launch.initialTurn
            setMessages(old => old.length ? old : [
              localMessage('user', launch.initialText!), localMessage('assistant', initial.reply),
            ])
          }
        }
      } finally { if (!controller.signal.aborted) setHistoryReady(true) }
    }
    void load()
    return () => controller.abort()
  }, [id, revision, launch])

  const completedVersion = run?.status === 'completed' ? run.outcome?.version ?? undefined : undefined
  useEffect(() => {
    const controller = new AbortController()
    api.itinerary(id, completedVersion, controller.signal).then(value => {
      setResult(value); setResultError('')
    }).catch(err => {
      if (controller.signal.aborted) return
      if (err instanceof ApiError && err.status === 404 && !completedVersion) setResultError('')
      else setResultError(errorMessage(err))
    }).finally(() => { if (!controller.signal.aborted) setItineraryChecked(true) })
    return () => controller.abort()
  }, [id, completedVersion, revision])

  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight
  }, [messages])

  async function perform(name: string, task: () => Promise<void>) {
    if (lock.current) return
    lock.current = true
    setBusy(name); setError('')
    try { await task() } catch (err) { setError(errorMessage(err)) }
    finally { lock.current = false; setBusy('') }
  }

  function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!text.trim()) return
    const value = text.trim()
    void perform('message', async () => {
      const reply = await api.send(id, value)
      setMessages(old => [...old, localMessage('user', value), localMessage('assistant', reply.reply)])
      setTrip(reply.trip); setTurn(reply)
      if (reply.status !== 'provider_unavailable') setText('')
    })
  }
  function save(patch: RequirementsPatch) {
    void perform('save', async () => {
      if (Object.keys(patch).length) {
        setTrip(await api.update(id, patch)); setTurn(undefined); setReview(false)
      }
      setEdit(false)
    })
  }

  async function saveQuestionnaire(patch: RequirementsPatch) {
    if (Object.keys(patch).length) {
      setTrip(await api.update(id, patch))
      setTurn(undefined)
    }
  }

  async function confirm() {
    setTrip(await api.confirm(id))
    setReview(false)
    setTurn(undefined)
  }

  if (loadError) return <main className="shell simple"><Link to="/" className="back"><ArrowLeft size={16} /> Back to trips</Link><Notice>{loadError} <button className="text-button" onClick={() => setRevision(n => n + 1)}>Try again</button></Notice></main>
  if (!trip) return <main className="shell simple"><Loading>Opening your trip…</Loading></main>
  if (trip.status === 'legacy_needs_review') return <main className="shell simple"><Link to="/" className="back"><ArrowLeft size={16} /> Back to trips</Link><h1>{trip.legacy_requirements.destination}</h1><Notice>{trip.review_reasons.join(' ')}</Notice></main>
  const r = trip.requirements
  const missing = missingFields(r)
  const active = Boolean(runId && (!run || run.status === 'running' || run.status === 'queued'))
  const locations = run?.outcome?.destination_resolution?.candidates ?? []
  const outcome = run?.outcome
  const latestInteraction = messages.filter(message => message.role === 'assistant').at(-1)?.interaction
  const clarification = turn?.missing ?? (Array.isArray(latestInteraction?.missing) ? latestInteraction.missing.filter(value => typeof value === 'string') : [])
  const blocked = !!busy || active
  const retrievingVersion = Boolean(completedVersion && result?.version !== completedVersion)
  const canGenerate = trip.status === 'confirmed' && !blocked && itineraryChecked && !resultError && !retrievingVersion

  return <main className="shell discovery">
    <Link to="/" className="back"><ArrowLeft size={16} /> My trips</Link>
    <div className="discovery-title"><div><p className="eyebrow"><MapPin size={15} /> TRIP DISCOVERY</p><h1>{r.destination}</h1></div>
      <span className={'state ' + (trip.status === 'confirmed' ? 'confirmed' : '')}>{trip.status === 'confirmed' ? <><Check size={15} /> Confirmed</> : 'Draft'}</span></div>
    {error && <Notice>{error}</Notice>}
    {guided && !active ? <section className="panel guided-panel" aria-labelledby="guided-heading">
      <div className="panel-heading"><div className="icon-tile"><PencilLine size={19} /></div><div>
        <h2 id="guided-heading">Guided questionnaire</h2><p>Work through your trip details at your own pace.</p>
      </div></div>
      <div className="requirements-body">
        <RequirementsEditor initial={r} save={save} cancel={() => chooseMode('chat')} busy={blocked} guide={{
          canConfirm: (draft) => missingFields(draft).length === 0,
          review: (draft) => <><h3 className="questionnaire-review">Review your trip</h3>
            {missingFields(draft).length > 0 && <div className="missing"><strong>Required before confirmation</strong>
              <p>{missingFields(draft).join(', ')}.</p></div>}
            <Summary r={draft} />
          </>,
          confirm: (patch) => void perform('confirm', async () => {
            await saveQuestionnaire(patch)
            await confirm()
            setMobileOpen(true)
            chooseMode('chat')
          }),
          switchToChat: (patch) => void perform('save', async () => {
            await saveQuestionnaire(patch)
            chooseMode('chat')
          }),
        }} />
      </div>
    </section> : <div className="discovery-grid">
      <section className="panel conversation" aria-labelledby="conversation-heading">
        <div className="panel-heading"><div className="icon-tile"><Compass size={19} /></div><div><h2 id="conversation-heading">Trip conversation</h2><p>Share details and review what was saved.</p></div>
          {!result && <button className="button secondary compact discover-switch" disabled={blocked || edit} onClick={() => chooseMode('guided')}>Use questionnaire</button>}
        </div>
        <div className="conversation-log" ref={log} role="log" aria-label="Conversation messages">
          {!historyReady && <Loading>Loading conversation…</Loading>}
          {historyError && <Notice>{historyError} <button className="text-button" onClick={() => setRevision(n => n + 1)}>Reload history</button></Notice>}
          {historyReady && !historyError && !messages.length && <p className="empty-chat">Tell us where you’re starting, when you’d like to go and what you want to do.</p>}
          {messages.map(message => <article className={'message ' + message.role} key={message.id}>
            <strong>{message.role === 'assistant' ? 'Traveller AI' : 'You'}</strong><p>{message.text}</p>
          </article>)}
          {busy === 'message' && <Loading>Reading your message…</Loading>}
        </div>
        {clarification.length > 0 && trip.status !== 'confirmed' && <p className="clarification-note">To clarify: {clarification.map(label).join(', ')}.</p>}
        {turn?.rejected.length ? <Notice>{turn.rejected.map(item => human(item.field)).join(', ')} still need clarification.</Notice> : null}
        {!result && itineraryChecked && !completedVersion && <form className="composer" onSubmit={send}>
          <label className="sr-only" htmlFor="trip-message">Message Traveller AI</label>
          <textarea id="trip-message" value={text} onChange={e => setText(e.target.value)} placeholder="Add a detail or answer a question…" maxLength={1200} required />
          <button className="button primary" disabled={blocked || !historyReady || !text.trim()} aria-label="Send message"><Send size={17} /></button>
        </form>}
        {!!locations.length && outcome?.status === 'clarification_required' && runId && <div className="run-panel">
          <h3>Which destination did you mean?</h3>
          {locations.map((item, index) => <button className="button secondary candidate" key={index} disabled={!!busy} onClick={() => void perform('destination', async () => {
            setTrip(await api.choose(id, runId, index)); select(null); setTurn(undefined)
          })}>{[item.city, item.county, item.region].filter(Boolean).join(', ')} <ArrowRight size={16} /></button>)}
        </div>}
        {run && (active || run.status === 'failed' || outcome?.status === 'generation_failed') && <div className="run-panel" aria-live="polite">
          <h3>{active ? 'Preparing your itinerary' : 'Generation could not finish'}</h3>
          {active && !run.stages.length && <Loading>Waiting for the first update…</Loading>}
          {run.stages.length > 0 && <ol className="stages">{run.stages.map((stage, index) =>
            <li key={index}>{active && index === run.stages.length - 1 ? <Loading>{stageLabels[stage] ?? human(stage)}</Loading> : <><Check size={16} />{stageLabels[stage] ?? human(stage)}</>}</li>)}</ol>}
          {!active && <Notice>{outcome?.issues?.map(issue => issue.detail).join(' ') || outcome?.detail || 'The run was interrupted or could not finish. You can start another run.'}</Notice>}
        </div>}
        {connection && <div className="run-panel"><p role="status">{connection}</p><button className="text-button" onClick={retry}>Reconnect to run</button></div>}
        {outcome?.status === 'clarification_required' && locations.length === 0 &&
          <div className="run-panel"><Notice>{outcome.detail || 'The destination needs clarification. Edit the requirements before trying again.'}</Notice></div>}
        {retrievingVersion && !resultError && <div className="run-panel"><Loading>Opening the saved itinerary?</Loading></div>}
        {resultError && <div className="run-panel"><Notice>{resultError} <button className="text-button" onClick={() => setRevision(n => n + 1)}>Retry retrieval</button></Notice></div>}
        {result && <div className="run-panel completion"><CircleCheck size={23} /><div><h3>Your itinerary is saved</h3>
          <p>{result.itinerary.requirements.destination} · {result.itinerary.requirements.duration_days} days · Version {result.version}</p>
          <p>{result.status === 'budget_incomplete' ? 'Some costs are still unknown.' : 'Itinerary generation completed.'}</p></div></div>}
      </section>
      <aside className={'panel requirements ' + (mobileOpen ? 'expanded' : '')}>
        <button type="button" className="mobile-requirements" aria-expanded={mobileOpen} aria-controls="requirements-content" onClick={() => setMobileOpen(!mobileOpen)}>
          Trip requirements <span>{mobileOpen ? '−' : '+'}</span>
        </button>
        <div className="requirements-content" id="requirements-content">
          <div className="panel-heading"><div><h2>{review ? 'Review your trip' : 'Trip requirements'}</h2><p>{review ? 'Check the details before confirming.' : 'Details currently saved to this trip.'}</p></div>
            {!edit && <button className="button secondary compact" disabled={blocked} onClick={() => setEdit(true)}><PencilLine size={15} /> Edit</button>}</div>
          <div className="requirements-body">
            {edit ? <RequirementsEditor initial={r} save={save} cancel={() => setEdit(false)} busy={!!busy} /> : <>
              {missing.length > 0 && <div className="missing"><strong>Required before confirmation</strong><p>{missing.join(', ')}.</p></div>}
              <Summary r={r} />
              <div className="review-actions">
                {trip.status === 'confirmed' ? <button className="button primary" disabled={!canGenerate} onClick={() => void perform('generation', async () => {
                  select(await api.generate(id, result?.version))
                })}><Sparkles size={16} /> {active ? 'Generating…' : result ? 'Generate new version' : 'Generate itinerary'}</button>
                : review ? <button className="button primary" disabled={blocked || missing.length > 0} onClick={() => void perform('confirm', confirm)}>Confirm requirements <Check size={16} /></button>
                : <button className="button primary" disabled={blocked} onClick={() => setReview(true)}>Review requirements <ArrowRight size={16} /></button>}
              </div>
            </>}
          </div>
        </div>
      </aside>
    </div>}
  </main>
}

function localMessage(role: Message['role'], text: string): Message {
  return { id: crypto.randomUUID(), role, text, created_at: new Date().toISOString(), interaction: {} }
}

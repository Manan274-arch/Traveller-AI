import { LocalUsageFields, hasLocalUsage } from './LocalUsageFields'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { ArrowLeft, ArrowRight, Check, Compass, MapPin, PencilLine, Send, Sparkles } from 'lucide-react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { api, ApiError, errorMessage } from './api'
import type { LocalUsage, ItineraryResult, Message, Requirements, RequirementsPatch, Trip, Turn } from './contracts'
import type { DiscoveryLaunch } from './Landing'
import { formErrors, journeyReviewErrors, RequirementsEditor } from './RequirementsEditor'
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
const fieldLabels: Record<string, string> = {
  origin: 'Starting city', destination: 'Destination', duration_days: 'Trip length', travel_dates: 'Travel dates',
  travellers: 'Number of travellers', budget: 'Group budget', 'budget.amount': 'Group budget',
  'transport.return_required': 'One-way or return trip', 'transport.intercity.outbound.mode': 'Outbound travel mode',
  'transport.intercity.return.mode': 'Return travel mode', transport: 'Transport preferences',
  'transport.vehicle.use_locally': 'Whether you will use your car locally', existing_bookings: 'Existing bookings',
  accommodation: 'Accommodation preferences', 'accommodation.room_count': 'Room count',
}
const label = (value: string) => fieldLabels[value.replace(/^requirements\./, '')] ??
  (value.includes('.') ? 'Trip details' : value.replaceAll('_', ' '))
function displayMessage(message: Message) {
  // Older saved deterministic replies exposed internal field paths.
  if (message.role === 'assistant' && /^Please clarify transport\.return required\.?$/.test(message.text))
    return 'Will you need a return journey, or is this a one-way trip?'
  return message.text
}
const human = (value: string) => label(value).replace(/^./, char => char.toUpperCase())
const currency = (value: string) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 }).format(Number(value))

function missingFields(r: Requirements) {
  return [
    !r.origin && 'Origin', r.duration_days == null && 'Trip duration', !r.travel_dates && 'Travel dates',
    r.travellers == null && 'Number of travellers', !r.budget && 'Group budget',
    r.transport?.return_required == null && 'Whether return travel is needed', r.existing_bookings == null && 'Existing bookings',
  ].filter(Boolean).concat(Object.values(journeyReviewErrors(r))) as string[]
}

function dateText(r: Requirements) {
  const dates = r.travel_dates
  if (!dates) return 'Not supplied'
  if (dates.precision === 'exact') return dates.start_date
  if (dates.precision === 'month') return new Intl.DateTimeFormat('en-IN', { month: 'long', year: 'numeric' }).format(new Date(dates.year, dates.month - 1, 1))
  return dates.earliest_start + ' to ' + dates.latest_start + ' (start window)'
}

function Summary({ r, concise = false }: { r: Requirements; concise?: boolean }) {
  const mode = (m: NonNullable<Requirements['transport']>['intercity'], key: 'outbound' | 'return') => m?.[key]
    ? human(m[key].mode) + ' · ' + human(m[key].strength) : 'No preference supplied'
  const rows = [
    ['Destination', r.destination], ['Origin', r.origin ?? 'Not supplied'], ['Dates', dateText(r)],
    ['Duration', r.duration_days ? r.duration_days + ' days' : 'Not supplied'],
    ['Travellers', r.travellers ? String(r.travellers) : 'Not supplied'],
    ['Group budget', r.budget ? currency(r.budget.amount) : 'Not supplied'],
    ['Outbound travel', mode(r.transport?.intercity ?? null, 'outbound')],
    ['Return travel', r.transport?.return_required === false ? 'One-way trip' : r.transport?.return_required === true ? (r.transport.intercity?.outbound && !r.transport.intercity.return ? mode(r.transport.intercity, 'outbound') + ' (same as outbound unless you change it)' : mode(r.transport.intercity, 'return')) : 'Not supplied'],
    ['Local transport', [...(r.transport?.vehicle?.use_locally ? ['My own car'] : []), ...(r.transport?.local_modes?.map(human) ?? [])].join(', ') || 'Optional'],
    ['Accommodation', [
      r.accommodation?.category && { budget: 'Budget', mid_range: 'Mid-range', premium: 'Premium' }[r.accommodation.category],
      r.accommodation?.room_type && human(r.accommodation.room_type),
    ].filter(Boolean).join(' · ') || 'Optional'],
    ['Rooms and nights', r.accommodation?.room_count != null || r.accommodation?.stay_nights != null
      ? (r.accommodation?.room_count ?? 'Unspecified') + ' rooms · ' + (r.accommodation?.stay_nights ?? 'Unspecified') + ' nights' : 'Optional'],
    ['Vehicle', r.transport?.vehicle ? [r.transport.vehicle.fuel_type && human(r.transport.vehicle.fuel_type),
      r.transport.vehicle.use_locally != null && (r.transport.vehicle.use_locally ? 'Use locally' : 'Intercity only'),
      r.transport.vehicle.mileage_km_per_litre && r.transport.vehicle.mileage_km_per_litre + ' km/L',
      r.transport.vehicle.fuel_price_inr_per_litre && currency(r.transport.vehicle.fuel_price_inr_per_litre) + '/L'].filter(Boolean).join(' · ') || 'Details supplied' : 'Optional'],
    ['Interests', r.preferences.interests?.join(', ') || 'Optional'],
    ['Pace', r.preferences.pace ? human(r.preferences.pace) : 'Optional'],
    ['Arrival-day sightseeing starts', r.preferences.arrival_day_start_minute == null ? 'Optional' : String(Math.floor(r.preferences.arrival_day_start_minute / 60)).padStart(2, '0') + ':' + String(r.preferences.arrival_day_start_minute % 60).padStart(2, '0')],
    ['Departure-day sightseeing ends', !r.transport?.return_required || r.preferences.departure_day_end_minute == null ? 'Optional' : String(Math.floor(r.preferences.departure_day_end_minute / 60)).padStart(2, '0') + ':' + String(r.preferences.departure_day_end_minute % 60).padStart(2, '0')],
    ['Existing bookings', r.existing_bookings?.length ? r.existing_bookings.map(b => b.label).join(', ') : r.existing_bookings ? 'None declared' : 'Not supplied'],
    ['Hard constraints', r.hard_constraints.join(', ') || 'None supplied'],
  ]
  return <><dl className="summary-list">{rows.filter(([title, value]) => !concise || !['Optional', 'Not supplied', 'None supplied'].includes(value) || ['Origin', 'Dates', 'Duration', 'Travellers', 'Group budget', 'Return travel', 'Existing bookings'].includes(title)).map(([title, value]) => <div key={title}><dt>{title}</dt><dd>{value}</dd></div>)}</dl>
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
  const [errorArea, setErrorArea] = useState(launch?.launchError ? 'message' : 'page')
  const [error, setError] = useState(launch?.launchError ?? '')
  const [loadError, setLoadError] = useState('')
  const [historyError, setHistoryError] = useState('')
  const [historyReady, setHistoryReady] = useState(false)
  const [busy, setBusy] = useState('')
  const [edit, setEdit] = useState(false)
  const [review, setReview] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [reviewError, setReviewError] = useState('')
  const [formFailure, setFormFailure] = useState<unknown>(null)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [revision, setRevision] = useState(0)
  const [localUsage, setLocalUsage] = useState<LocalUsage>()
  const [result, setResult] = useState<ItineraryResult | null>(null)
  const [resultError, setResultError] = useState('')
  const [itineraryChecked, setItineraryChecked] = useState(false)
  const lock = useRef(false)
  const log = useRef<HTMLDivElement>(null)
  const generationButton = useRef<HTMLButtonElement>(null)
  const focusGeneration = useRef(false)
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
    if (busy || trip?.status !== 'confirmed' || !result?.itinerary) return
    if (runId && (!run || run.status !== 'completed' || !completedVersion || completedVersion !== result.version)) return
    void navigate('/trips/' + id + '/itinerary', { replace: true })
  }, [id, trip?.status, runId, run, completedVersion, result, navigate, busy])

  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight
  }, [messages])

  useEffect(() => {
    if (!review) return
    const heading = document.getElementById('trip-review-heading')
    heading?.focus({ preventScroll: true })
    heading?.scrollIntoView?.({ block: 'start' })
  }, [review])

  useEffect(() => {
    if (focusGeneration.current && trip?.status === 'confirmed' && !busy && generationButton.current) {
      focusGeneration.current = false
      generationButton.current.focus({ preventScroll: true })
      generationButton.current.scrollIntoView?.({ block: 'center', behavior: 'smooth' })
    }
  }, [trip?.status, busy, review, itineraryChecked])

  async function perform(name: string, task: () => Promise<void>) {
    if (lock.current) return
    lock.current = true
    setBusy(name); setError(''); setErrorArea(name === 'message' || name === 'generation' ? name : 'page')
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
      if (reply.trip.status === 'draft' && run?.outcome?.status === 'clarification_required') select(null)
      if (reply.status !== 'provider_unavailable') setText('')
    })
  }
  async function saveQuestionnaire(patch: RequirementsPatch) {
    const updated = Object.keys(patch).length ? await api.update(id, patch) : trip
    if (!updated || updated.status === 'legacy_needs_review') throw new Error('Open the trip before changing its details.')
    if (updated !== trip) {
      setTrip(updated)
      setTurn(undefined)
      if (run?.outcome?.status === 'clarification_required') select(null)
    }
    return updated.requirements
  }

  function showReview() {
    setReview(true)
    setMobileOpen(true)

  }

  async function saveForReview(patch: RequirementsPatch) {
    const requirements = await saveQuestionnaire(patch)
    setReviewError(''); setFormFailure(null); setEdit(false)
    setFeedback('Trip details saved. Check them before confirming.')
    showReview()
    return requirements
  }

  function confirm() {
    void perform('confirm', async () => {
      setReviewError('')
      try {
        setTrip(await api.confirm(id))
        focusGeneration.current = true
        setMobileOpen(true)
        setTurn(undefined)
        setFeedback('Trip confirmed. You can now generate your itinerary.')
      } catch (err) {
        const info = formErrors(err)
        if (Object.keys(info.fields).length) {
          setFormFailure(err)
          setReview(false)
          if (!guided) setEdit(true)
        } else setReviewError(info.notice)
      }
    })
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
  const canGenerate = trip.status === 'confirmed' && missing.length === 0 && !blocked && locations.length === 0 && itineraryChecked && !resultError && !retrievingVersion

  const reviewContent = <>
    {missing.length > 0 && <div className="missing"><strong>Still needed</strong><p>{missing.join(', ')}.</p></div>}
    <Summary r={r} concise />
    {hasLocalUsage(r.transport) && <details className="topic-disclosure">
      <summary>Local travel estimates</summary>
      <LocalUsageFields transport={r.transport} usage={localUsage ?? result?.local_usage ?? {}} change={setLocalUsage} />
    </details>}
    <div className="editor-submit">
      {feedback && <p className="success-feedback" role="status">{feedback}</p>}
      {reviewError && <Notice>{reviewError}</Notice>}
      {error && errorArea === 'generation' && <Notice>{error}</Notice>}
      <div className="review-actions">
        <button className="button secondary" disabled={blocked} onClick={() => {
          setFormFailure(null); setReview(false); setFeedback(''); setReviewError('')
          if (!guided) setEdit(true)
        }}>Edit my trip</button>
      </div>
      <div className="generation-cta">
        {trip.status === 'confirmed' ? <><p className="generation-ready"><Check size={18} /> Your trip details are confirmed.</p>
        <button ref={generationButton} className="button primary" disabled={!canGenerate} onClick={() => void perform('generation', async () => {
          select(await api.generate(id, result?.version ?? undefined, hasLocalUsage(r.transport) ? localUsage ?? result?.local_usage ?? undefined : undefined))
          if (guided) chooseMode('chat')
        })}><Sparkles size={19} /> {active ? 'Generating itinerary…' : busy === 'generation' ? 'Starting itinerary…' : locations.length ? 'Choose a location to continue' : result ? 'Generate new version' : 'Generate itinerary'} <ArrowRight size={18} /></button></>
        : <button className="button primary" disabled={blocked || missing.length > 0} onClick={confirm}>
          {busy === 'confirm' ? 'Confirming your trip…' : 'Confirm my trip'} <Check size={16} />
        </button>}
      </div>
    </div>
  </>

  return <main className="shell discovery">
    <Link to="/" className="back"><ArrowLeft size={16} /> My trips</Link>
    <div className="discovery-title"><div><p className="eyebrow"><MapPin size={15} /> TRIP DISCOVERY</p><h1>{r.destination}</h1></div>
      <span className={'state ' + (trip.status === 'confirmed' ? 'confirmed' : '')}>{trip.status === 'confirmed' ? <><Check size={15} /> Confirmed</> : 'Draft'}</span></div>
    {error && errorArea === 'page' && <Notice>{error}</Notice>}
    {guided && !active && locations.length === 0 ? <section className="panel guided-panel" aria-labelledby={review ? "trip-review-heading" : "guided-heading"}>
      <div className="panel-heading"><div className="icon-tile"><PencilLine size={19} /></div><div>
        <h2 id={review ? "trip-review-heading" : "guided-heading"} tabIndex={review ? -1 : undefined}>{review ? "Review your trip" : "Plan step by step"}</h2><p>{review ? "Check your details and confirm when you are ready." : "Start with the essentials. Personalise only if you want to."}</p>
      </div></div>
      <div className="requirements-body">
        {review ? reviewContent : <RequirementsEditor tripId={id} initial={r} save={saveForReview} failure={formFailure}
          switchToChat={async (patch) => {
            const requirements = await saveQuestionnaire(patch)
            setFeedback('Draft saved. Continue in chat whenever you are ready.')
            setFormFailure(null)
            chooseMode('chat')
            return requirements
          }} />}
      </div>
    </section> : <div className="discovery-grid">
      <section className="panel conversation" aria-labelledby="conversation-heading">
        <div className="panel-heading"><div className="icon-tile"><Compass size={19} /></div><div><h2 id="conversation-heading">Trip conversation</h2><p>Share details and review what was saved.</p></div>
          {(!result || trip.status === 'draft') && <button className="button secondary compact discover-switch" disabled={blocked || edit} onClick={() => { setReview(false); setFeedback(''); setFormFailure(null); chooseMode('guided') }}>Use questionnaire</button>}
        </div>
        <div className="conversation-log" ref={log} role="log" aria-label="Conversation messages">
          {!historyReady && <Loading>Loading conversation…</Loading>}
          {historyError && <Notice>{historyError} <button className="text-button" onClick={() => setRevision(n => n + 1)}>Reload history</button></Notice>}
          {historyReady && !historyError && !messages.length && <p className="empty-chat">Tell us where you’re starting, when you’d like to go and what you want to do.</p>}
          {messages.map(message => <article className={'message ' + message.role} key={message.id}>
            <strong>{message.role === 'assistant' ? 'Traveller AI' : 'You'}</strong><p>{displayMessage(message)}</p>
          </article>)}
          {busy === 'message' && <Loading>Reading your message…</Loading>}
        </div>
        {clarification.length > 0 && trip.status !== 'confirmed' && <p className="clarification-note">To clarify: {clarification.map(label).join(', ')}.</p>}
        {turn?.rejected.length ? <Notice>{turn.rejected.map(item => human(item.field)).join(', ')} still need clarification.</Notice> : null}
        {error && errorArea === 'message' && <Notice>{error}</Notice>}
        {(!result || trip.status === 'draft') && itineraryChecked && (!completedVersion || trip.status === 'draft') && <form className="composer" onSubmit={send}>
          <div className="composer-field"><label htmlFor="trip-message">Message Traveller AI <span className="required-mark" aria-hidden="true">*</span></label>
          <textarea id="trip-message" value={text} onChange={e => setText(e.target.value)} placeholder="Add a detail or answer a question…" maxLength={1200} required /></div>
          <button className="button primary" disabled={blocked || !historyReady || !text.trim()} aria-label="Send message"><Send size={17} /></button>
        </form>}
        {!!locations.length && outcome?.status === 'clarification_required' && runId && <div className="run-panel">
          <h3>{outcome.location_field === 'origin' ? 'Which starting location did you mean?' : 'Which destination did you mean?'}</h3>
          <p className="small-note">Choose the correct place and we’ll continue automatically.</p>
          {error && errorArea === 'generation' && <Notice>{error}</Notice>}
          {locations.map((item, index) => <button className="button secondary candidate" key={index} disabled={blocked || !itineraryChecked || !!resultError} onClick={() => void perform('generation', async () => {
            const usage = outcome.local_usage ?? localUsage ?? result?.local_usage ?? undefined
            const chosen = await api.choose(id, runId, index)
            setTrip(chosen); select(null); setTurn(undefined); showReview()
            setLocalUsage(usage)
            try {
              const confirmed = await api.confirm(id)
              setTrip(confirmed)
            } catch (err) {
              setReviewError(formErrors(err).notice)
              setFormFailure(err)
              setFeedback('')
              setReview(false); setEdit(true)
              setError(errorMessage(err)); setErrorArea('page')
              return
            }
            setFeedback('Location confirmed. Continuing your itinerary…')
            if (guided) chooseMode('chat')
            select(await api.generate(id, result?.version ?? undefined, usage))
          })}>{[...new Set([item.city, item.county, item.region].filter(Boolean))].join(', ')} <ArrowRight size={16} /></button>)}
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
        {result && <div className="run-panel"><Link className="text-button" to={'/trips/' + id + '/itinerary'}>Open the saved itinerary <ArrowRight size={16} /></Link></div>}
        {retrievingVersion && !resultError && <div className="run-panel"><Loading>Opening the saved itinerary…</Loading></div>}
        {resultError && <div className="run-panel"><Notice>{resultError} <button className="text-button" onClick={() => setRevision(n => n + 1)}>Retry retrieval</button></Notice></div>}
      </section>
      <aside className={'panel requirements ' + (mobileOpen ? 'expanded' : '')}>
        <button type="button" className="mobile-requirements" aria-expanded={mobileOpen} aria-controls="requirements-content" onClick={() => setMobileOpen(!mobileOpen)}>
          Trip requirements <span>{mobileOpen ? '−' : '+'}</span>
        </button>
        <div className="requirements-content" id="requirements-content">
          <div className="panel-heading"><div><h2 id={review ? 'trip-review-heading' : undefined} tabIndex={review ? -1 : undefined}>{review ? 'Review your trip' : 'Trip requirements'}</h2><p>{review ? 'Check the details before confirming.' : 'Details currently saved to this trip.'}</p></div>
            {!edit && <button className="button secondary compact" disabled={blocked} onClick={() => { setFormFailure(null); setEdit(true) }}><PencilLine size={15} /> Edit</button>}</div>
          <div className="requirements-body">
            {edit ? <RequirementsEditor tripId={id} initial={r} save={saveForReview} failure={formFailure} cancel={() => setEdit(false)} />
              : review || trip.status === 'confirmed' ? reviewContent : <>
                {missing.length > 0 && <div className="missing"><strong>Still needed</strong><p>{missing.join(', ')}.</p></div>}
                <Summary r={r} concise />
                {feedback && <p className="success-feedback" role="status">{feedback}</p>}
                <div className="review-actions">
                  <button className="button primary" disabled={blocked} onClick={showReview}>Review my trip <ArrowRight size={16} /></button>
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

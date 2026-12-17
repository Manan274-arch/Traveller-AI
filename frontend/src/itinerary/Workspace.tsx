import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, BedDouble, CircleDollarSign, History, MessageCircle, Wallet, CalendarDays, Clock3, ExternalLink, MapPin, Route, TrainFront, Users, Utensils } from 'lucide-react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { api, ApiError, errorMessage } from '../api'
import type { Activity, Attraction, Evidence, ItineraryDay, ItineraryResult, RouteLeg, Turn } from '../contracts'
import { Brand, Loading, Notice } from '../ui'
import { AccommodationPanel } from './AccommodationPanel'
import { BudgetPanel } from './BudgetPanel'
import type { ReactNode } from 'react'
import { TripAssistant } from './TripAssistant'
import { TripHistory } from './TripHistory'
import { PaceChange, ReplaceAttraction } from './PlanChanges'
import { TransportPanel } from './TransportPanel'
import { isSaved, rupees, workspaceError, type SavedItinerary, type Save } from './workspaceData'
import ItineraryMap from './ItineraryMap'
import './workspace.css'

const readable = (value: string) => value.replaceAll('_', ' ').replace(/^./, char => char.toUpperCase())
const dateLabel = (date: string) => new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(new Date(date + 'T00:00:00Z'))
const time = (minutes: number) => String(Math.floor(minutes / 60)).padStart(2, '0') + ':' + String(minutes % 60).padStart(2, '0')
const routeStatus = { verified_network: 'Verified network', matrix_only: 'Matrix estimate', straight_line_only: 'Straight-line fallback', unresolved: 'Route unavailable' }
const icons = { visit: MapPin, meal: Utensils, buffer: Clock3, transfer: Route }

function sourceUrl(raw: string) {
  try {
    const url = new URL(raw)
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url : null
  } catch { return null }
}

function Sources({ entries, heading = 'Sources' }: { entries: Evidence[]; heading?: string }) {
  if (!entries.length) return null
  return <details className="evidence"><summary>{heading} ({entries.length})</summary><ul>
    {entries.map(item => {
      const url = sourceUrl(item.source_url)
      return <li key={item.id}><strong>{readable(item.claim)}</strong><span>
        {url && <a href={url.href} target="_blank" rel="noopener noreferrer">{url.hostname} <ExternalLink size={12} /></a>}
        {item.attribution && <span>{item.attribution}</span>}
        {item.retrieved_at && <span>Retrieved {dateLabel(item.retrieved_at.slice(0, 10))}</span>}
      </span></li>
    })}
  </ul></details>
}

function Leg({ leg, names, transit }: { leg: RouteLeg; names: Map<string, string>; transit: boolean }) {
  const { travel } = leg
  return <div className="leg-detail">
    <div>{names.get(leg.origin_id) ?? 'Previous stop'} → {names.get(leg.destination_id) ?? 'Next stop'}</div>
    <p>{[
      routeStatus[travel.status],
      travel.profile === 'foot-walking' ? 'Walking' : transit ? 'Road estimate' : 'Driving network',
      travel.distance_m !== null && (travel.distance_m / 1000).toLocaleString('en-IN', { maximumFractionDigits: 2 }) + ' km',
      travel.duration_s !== null && 'about ' + Math.ceil(travel.duration_s / 60) + ' min',
    ].filter(Boolean).join(' · ')}</p>
  </div>
}

function Timeline({ day, names, evidence, selected, select, transit, replace }: {
  day: ItineraryDay; names: Map<string, string>; evidence: Evidence[]; selected: string | null; select: (id: string) => void; transit: boolean; replace?: (attraction: Attraction) => ReactNode
}) {
  let legIndex = 0
  let visitIndex = 0
  const activities = day.activities.map(activity => ({
    activity, leg: activity.kind === 'transfer' ? day.routes[legIndex++] : undefined,
  })).sort((a, b) => a.activity.start_minute - b.activity.start_minute)
  return <section className="panel itinerary-timeline" aria-label="Itinerary timeline">
    <div className="panel-heading"><CalendarDays size={21} /><div><h2>{day.theme}</h2><p>{day.date ? dateLabel(day.date) + ' · ' : ''}Times in India Standard Time</p></div></div>
    <div className="timeline-body">
      {!activities.length && !day.routes.length && <p className="map-empty">No activities were scheduled for this day.</p>}
      <ol className="activity-list">{activities.map(({ activity, leg }, index) => {
        const place = activity.attraction
        const number = place && activity.kind === 'visit' ? ++visitIndex : null
        return <ActivityRow key={index} activity={activity} leg={leg} number={number} selected={Boolean(place && selected === place.id)}
          select={select} names={names} transit={transit} evidence={evidence} replace={replace} />
      })}</ol>
      {day.routes.slice(legIndex).map((leg, i) => <Leg key={i} leg={leg} names={names} transit={transit} />)}
    </div>
  </section>
}

function ActivityRow({ activity, leg, number, selected, select, names, transit, evidence, replace }: {
  activity: Activity; leg?: RouteLeg; number: number | null; selected: boolean; select: (id: string) => void
  names: Map<string, string>; transit: boolean; evidence: Evidence[]; replace?: (attraction: Attraction) => ReactNode
}) {
  const { attraction } = activity
  const Icon = icons[activity.kind]
  const fromHotel = leg?.origin_id.startsWith('hotel:')
  const toHotel = leg?.destination_id.startsWith('hotel:')
  return <li className={'activity-row kind-' + activity.kind + (fromHotel || toHotel ? ' hotel-leg' : '') + (selected ? ' current-activity' : '')}>
    <span className="activity-icon" aria-hidden="true">{number ?? (fromHotel || toHotel ? <BedDouble size={17} /> : <Icon size={17} />)}</span>
    {attraction && /^hawa mahal$/i.test(attraction.name) && <a className="visit-photo" href="https://commons.wikimedia.org/wiki/File:Hawa_Mahal_2011.jpg" aria-label="Hawa Mahal photo credit"><img src="/jaipur.jpg" alt="Hawa Mahal" loading="lazy" /></a>}
    {attraction && /^(amer|amber) fort$/i.test(attraction.name) && <a className="visit-photo" href="https://commons.wikimedia.org/wiki/File:Panorama_of_Amber_Fort.jpg" aria-label="Amer Fort photo credit"><img src="/amber-fort.jpg" alt="Amer Fort" loading="lazy" /></a>}
    <div className="activity-copy">
      <p className="activity-time">{time(activity.start_minute)}–{time(activity.end_minute)}</p>
      {attraction ? <button type="button" aria-pressed={selected} className="activity-select" onClick={() => select(attraction.id)}>{activity.title}</button>
        : <h3>{fromHotel ? 'Depart accommodation' : toHotel ? 'Return to accommodation' : activity.title}</h3>}
      {attraction?.description && <p>{attraction.description}</p>}
      {attraction && <p>{attraction.duration_estimated ? 'Estimated visit' : 'Visit duration'} · {attraction.visit_minutes} min</p>}
      {attraction && (attraction.opens_minute !== null || attraction.closes_minute !== null) && <p>Recorded hours · {[
        attraction.opens_minute !== null ? 'Opens ' + time(attraction.opens_minute) : '',
        attraction.closes_minute !== null ? 'Closes ' + time(attraction.closes_minute) : '',
      ].filter(Boolean).join(' · ')}</p>}
      {leg && <><Leg leg={leg} names={names} transit={transit} /><p>{activity.end_minute - activity.start_minute} min scheduled incl. buffer</p></>}
      {attraction && <Sources entries={evidence.filter(item => attraction.evidence_ids.includes(item.id))} />}
      {attraction && replace?.(attraction)}
    </div>
  </li>
}

const sections = { itinerary: [MapPin, 'Itinerary'], budget: [CircleDollarSign, 'Budget'], accommodation: [BedDouble, 'Accommodation'], transport: [TrainFront, 'Transport'] } as const

function ItineraryView({ result, id, save, busy, reload, stale, current, viewed, view, restore, send, feedback }: {
  result: SavedItinerary; id: string; save: Save; busy: boolean; reload: () => void; stale: boolean
  current: number; viewed?: number; view: (version?: number) => void; restore: (version: number) => Promise<void>;
  send: (message: string) => Promise<Turn>; feedback: string
}) {
  const data = result.itinerary
  const [query, setQuery] = useSearchParams()
  const requested = query.get('section')
  const section = Object.keys(sections).includes(requested ?? '') ? requested as keyof typeof sections : 'itinerary'
  const [tool, setTool] = useState<'assistant' | 'history'>()
  const [dayIndex, setDayIndex] = useState(0)
  const [selected, setSelected] = useState<string | null>(null)
  const readOnly = viewed !== undefined && viewed !== current
  const day = data.days[Math.min(dayIndex, data.days.length - 1)]
  const req = data.requirements
  const names = new Map(day?.activities.flatMap(item => item.attraction ? [[item.attraction.id, item.attraction.name] as const] : []))
  if (data.accommodation) names.set('hotel:' + data.accommodation.provider_id, data.accommodation.name)
  const dayKind = (item: ItineraryDay) => item.number === 1
    ? req.duration_days === 1 && req.transport?.return_required ? 'Arrival and departure day' : 'Arrival day'
    : item.number === req.duration_days && req.transport?.return_required ? 'Departure day' : 'Full day'
  const approximate = data.issues.some(issue => issue.code === 'route_unverified')
  const warnings = [...new Set(data.issues.filter(issue => !['route_unverified', 'road_proxy', 'provisional_schedule'].includes(issue.code))
    .map(issue => /^[a-z_]+$/.test(issue.detail) ? 'Planning information incomplete for ' + readable(issue.detail).toLowerCase() + '.' : issue.detail))]
  const assumptions = [...new Set(data.budget.expenses.flatMap(item => item.assumptions))]
  const dates = req.travel_dates
  const dateRange = dates?.precision === 'exact'
    ? data.days[0]?.date && data.days.at(-1)?.date
      ? dateLabel(data.days[0].date) + ' – ' + dateLabel(data.days.at(-1)!.date!) : dateLabel(dates.start_date)
    : dates?.precision === 'month' ? new Intl.DateTimeFormat('en-IN', {month:'long',year:'numeric',timeZone:'UTC'}).format(new Date(dates.year, dates.month - 1, 1))
    : dates?.precision === 'window' ? 'Start between ' + dateLabel(dates.earliest_start) + ' and ' + dateLabel(dates.latest_start) : 'Dates not fixed'

  return <div className="workspace-frame">
    <header className="workspace-rail">
      <Brand />
      <nav className="workspace-sections" aria-label="Workspace sections">
        <Link to="/#trips" aria-label="My trips" title="My trips"><ArrowLeft size={19} /><span>My trips</span></Link>
        {Object.entries(sections).map(([key, [Icon, title]]) => <button type="button" key={key} aria-label={title} title={title}
          aria-current={section === key ? 'page' : undefined} onClick={() => setQuery(old => {
            const next = new URLSearchParams(old)
            if (key === 'itinerary') next.delete('section')
            else next.set('section', key)
            return next
          })}><Icon size={19} /><span>{title}</span></button>)}
        <button type="button" aria-haspopup="dialog" aria-label="Trip history" title="Trip history" onClick={() => setTool('history')}><History size={19} /><span>Trip history</span></button>
        {!readOnly && <button type="button" aria-haspopup="dialog" aria-label="Trip assistant" title="Trip assistant" onClick={() => setTool('assistant')}><MessageCircle size={19} /><span>Trip assistant</span></button>}
      </nav>
    </header>
    <main className="itinerary-workspace workspace-main">
    <header className={'itinerary-title destination-header' + (/^jaipur(?:,|$)/i.test(req.destination ?? '') ? ' jaipur-art' : /^gokarna(?:,|$)/i.test(req.destination ?? '') ? ' gokarna-art' : '')}>
      <p className="eyebrow"><MapPin size={15} /> YOUR TRIP</p>
      <h1>{req.destination}</h1>
      <div className="itinerary-facts">
        {req.origin && <span><TrainFront size={16} /> From {req.origin}</span>}
        <span><CalendarDays size={16} /> {dateRange} · {req.duration_days} days</span>
        <span><Users size={16} /> {req.travellers} {req.travellers === 1 ? 'traveller' : 'travellers'}</span>
        {data.budget.total && <span><Wallet size={16} /> {rupees(data.budget.total)} group budget</span>}
        <span className="version-chip">Version {result.version}</span>
      </div>
    </header>
    {stale && <Notice>The saved itinerary has changed. <button className="text-button" onClick={reload}>Load latest version</button></Notice>}
    {readOnly && <div className="missing" role="status">You are viewing historical version {viewed}. This version is read-only.{' '}
      <button className="text-button" onClick={() => view()}>Return to current itinerary</button>
    </div>}
    {feedback && !readOnly && <p className="success-feedback" role="status">{feedback}</p>}
    <TripHistory id={id} current={current} viewed={viewed} view={version => { view(version); setTool(undefined) }}
      restore={async version => { await restore(version); setTool(undefined) }} busy={busy} open={tool === 'history'} close={() => setTool(undefined)} />
    {!readOnly && <TripAssistant id={id} busy={busy} send={send} open={tool === 'assistant'} close={() => setTool(undefined)} />}
    <div hidden={section !== 'accommodation'}>
      <AccommodationPanel id={id} snapshot={result} save={save} readOnly={readOnly} editing={busy} />
    </div>
    {section === 'budget' && <BudgetPanel id={id} snapshot={result} save={save} busy={busy} readOnly={readOnly} />}
    {section === 'transport' && <TransportPanel id={id} snapshot={result} save={save} busy={busy} readOnly={readOnly} />}
    {section === 'itinerary' && <>
    {result.status === 'budget_incomplete' && <Notice>Some costs are unknown. The itinerary’s total cost is incomplete.</Notice>}
    <p className="tab-disclaimer">Sightseeing and opening times should be checked before travel. {!(data.intercity ?? []).some(item => item.direction === 'outbound' && item.arrives_at) && 'Arrival-day sightseeing starts at ' + time(req.preferences.arrival_day_start_minute ?? 840) + ' (planned). '}{req.transport?.return_required && !(data.intercity ?? []).some(item => item.direction === 'return' && item.departs_at) && 'Last-day sightseeing ends by ' + time(req.preferences.departure_day_end_minute ?? (req.duration_days === 1 ? 1020 : 780)) + ' (planned). '}{data.local_modes.includes('public_transport') && 'Driving routes represent roads, not public transport schedules.'}</p>
    {!readOnly && <div className="itinerary-pace"><PaceChange key={result.version} id={id} snapshot={result} save={save} busy={busy} /></div>}
    {data.days.length > 0 && <nav className="day-picker" aria-label="Choose itinerary day">{data.days.map((item, index) =>
      <button type="button" className="day-choice" aria-pressed={item.number === day?.number} key={item.number} onClick={() => { setDayIndex(index); setSelected(null) }}>
        <strong>Day {item.number}</strong><span>{item.date ? dateLabel(item.date) : dayKind(item)}</span>
      </button>)}</nav>}
    {day ? <div className="itinerary-layout">
      <Timeline day={day} names={names} evidence={data.evidence} selected={selected} select={setSelected} transit={data.local_modes.includes('public_transport')}
        replace={!readOnly && data.attraction_alternatives?.length ? attraction =>
          <ReplaceAttraction key={result.version + ':' + attraction.id} id={id} version={result.version} attraction={attraction}
            alternatives={data.attraction_alternatives} day={day.number} save={save} busy={busy} /> : undefined} />
      <ItineraryMap key={day.number} day={day} hotel={data.accommodation} selected={selected} select={setSelected} />
    </div> : <div className="panel map-empty">This itinerary has no saved days to display.</div>}
    <section className="panel itinerary-notes">
      <h2>Planning notes</h2>
      {data.accommodation && <p><strong>Accommodation</strong> {data.accommodation.name}{data.accommodation.address && ' · ' + data.accommodation.address}</p>}
      {approximate && <p>Some legs use approximate connections or have no verified route. Check transport before travelling.</p>}
      {warnings.length > 0 && <ul>{warnings.map(warning => <li key={warning}>{warning}</li>)}</ul>}
      {assumptions.length > 0 && <details className="evidence"><summary>Budget assumptions</summary><ul>{assumptions.map(note => <li key={note}>{note}</li>)}</ul></details>}
      <Sources entries={data.evidence} heading="Itinerary sources" />
      {!data.evidence.length && <p>No source references were saved for this itinerary.</p>}
    </section>
    </>}
    </main>
  </div>
}

export function Workspace() {
  const { id = '' } = useParams()
  const [query, setQuery] = useSearchParams()
  const versionValue = Number(query.get('version'))
  const viewed = Number.isSafeInteger(versionValue) && versionValue > 0 ? versionValue : undefined
  const [result, setResult] = useState<ItineraryResult>()
  const [historical, setHistorical] = useState<ItineraryResult>()
  const [historyError, setHistoryError] = useState('')
  const [error, setError] = useState('')
  const [empty, setEmpty] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [busy, setBusy] = useState(false)
  const [stale, setStale] = useState(false)
  const [feedback, setFeedback] = useState('')
  const lock = useRef(false)
  const current = result?.version

  useEffect(() => {
    const controller = new AbortController()
    api.itinerary(id, undefined, controller.signal).then(value => {
      if (controller.signal.aborted) return
      setResult(old => isSaved(old) && isSaved(value) && old.version > value.version ? old : value)
      setStale(false)
    }).catch(err => {
      if (controller.signal.aborted) return
      if (err instanceof ApiError && err.status === 404) setEmpty(true)
      else setError(err instanceof ApiError && err.status === 0 ? errorMessage(err) : workspaceError(err))
    })
    return () => controller.abort()
  }, [id, attempt])

  useEffect(() => {
    if (!viewed || viewed === current) return
    const controller = new AbortController()
    api.itinerary(id, viewed, controller.signal).then(value => {
      if (!controller.signal.aborted) setHistorical(value)
    }).catch(failure => {
      if (!controller.signal.aborted) setHistoryError(workspaceError(failure))
    })
    return () => controller.abort()
  }, [id, viewed, current])

  function view(version?: number) {
    setHistoryError('')
    setQuery(old => {
      const next = new URLSearchParams(old)
      if (version) next.set('version', String(version))
      else next.delete('version')
      return next
    })
  }

  async function exclusive<T>(task: () => Promise<T>): Promise<T> {
    if (lock.current || stale) throw new ApiError(409, '', 'stale_version')
    lock.current = true
    setBusy(true); setFeedback('')
    try { return await task() }
    catch (failure) {
      if (failure instanceof ApiError && failure.code === 'stale_version') setStale(true)
      throw failure
    } finally { lock.current = false; setBusy(false) }
  }
  const save: Save = async task => exclusive(async () => {
    const updated = await task()
    if (updated.status === 'clarification_required') throw new ApiError(409, '', 'schedule_conflict')
    if (!isSaved(updated.result)) throw new Error('No saved update returned.')
    setResult(updated.result)
    setFeedback(updated.status === 'unchanged' ? 'The itinerary is unchanged.' : 'Itinerary changes saved.')
  })

  const send = async (message: string) => exclusive(async () => {
    const latest = await api.itinerary(id)
    if (!isSaved(latest) || latest.version !== current) throw new ApiError(409, '', 'stale_version')
    const reply = await api.send(id, message)
    if (reply.itinerary_version && ['modified', 'budget_incomplete'].includes(reply.status)) {
      try {
        const updated = await api.itinerary(id, reply.itinerary_version)
        if (!isSaved(updated)) throw new Error('No saved update returned.')
        setResult(updated)
        setFeedback('Itinerary updated.')
      } catch {
        // The message was already sent. Let the user reload the saved version without sending again.
        setStale(true)
      }
    }
    return reply
  })

  const restore = async (version: number) => exclusive(async () => {
    if (current == null || version >= current) throw new ApiError(409, '', 'stale_version')
    const restored = await api.restore(id, current, version)
    if (!isSaved(restored)) throw new Error('No restored itinerary returned.')
    setResult(restored); view()
    setFeedback('Itinerary restored as version ' + restored.version + '. Earlier versions remain in your history.')
  })

  const isHistorical = viewed !== undefined && viewed !== current
  const shown = isHistorical ? historical?.version === viewed ? historical : undefined : result
  if (isSaved(result) && isSaved(shown)) return <>
    {error && <main className="shell"><Notice>{error}</Notice></main>}
    <ItineraryView id={id} result={shown} save={save} busy={busy} stale={stale}
      current={result.version} viewed={viewed} view={view} restore={restore} send={send} feedback={feedback}
      reload={() => { setError(''); setAttempt(n => n + 1) }} />
  </>
  if (isSaved(result) && isHistorical) return <main className="shell simple">
    <button className="text-button" onClick={() => view()}>Return to current itinerary</button>
    {historyError ? <Notice>{historyError}</Notice> : <Loading>Loading the previous itinerary…</Loading>}
  </main>
  return <main className="shell simple"><Link className="back" to={'/trips/' + id}><ArrowLeft size={16} /> Back to trip</Link>
    {error ? <Notice>{error} <button className="text-button" onClick={() => { setError(''); setAttempt(n => n + 1) }}>Retry</button></Notice>
      : empty || result ? <div className="panel map-empty"><h1>No saved itinerary</h1><p>Return to your trip to review and generate an itinerary.</p></div>
      : <Loading>Loading the saved itinerary…</Loading>}
  </main>
}

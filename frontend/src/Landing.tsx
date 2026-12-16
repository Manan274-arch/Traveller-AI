import { ArrowDown, ArrowRight, CalendarDays, Compass, ListChecks, MapPin, MessageCircle, Plus, TrainFront, Users, Waves, MountainSnow } from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, errorMessage } from './api'
import type { Trip, TripPage, Turn } from './contracts'
import { Loading, Notice, Overlay } from './ui'

const examples = [
  { destination: 'Jaipur, Rajasthan', label: 'Jaipur by train', icon: TrainFront, prompt: 'Plan a four-day trip to Jaipur from Delhi for two people travelling by train, with a budget of ₹25,000.' },
  { destination: 'Gokarna, Karnataka', label: 'Gokarna coast', icon: Waves, prompt: 'Plan a relaxed three-day trip to Gokarna from Bengaluru for two people by bus, with a budget of ₹18,000.' },
  { destination: 'Manali, Himachal Pradesh', label: 'A Manali escape', icon: MountainSnow, prompt: 'Plan a five-day trip to Manali from Chandigarh with mountain views, easy walks and a private room.' },
]
export type DiscoveryLaunch = { initialTurn?: Turn; initialText?: string; unsent?: string; launchError?: string }

export function Landing() {
  const [entry, setEntry] = useState<'chat' | 'guided'>()
  const [prompt, setPrompt] = useState('')
  const [destination, setDestination] = useState('')
  const [guidedDestination, setGuidedDestination] = useState('')
  const [startError, setStartError] = useState('')
  const [activeMethod, setActiveMethod] = useState<'guided' | 'chat'>('chat')
  const [starting, setStarting] = useState(false)
  const [trips, setTrips] = useState<Trip[]>([])
  const [page, setPage] = useState<TripPage>()
  const [listError, setListError] = useState('')
  const [loading, setLoading] = useState(true)
  const [reload, setReload] = useState(0)
  const lock = useRef(false)
  const planning = useRef<HTMLTextAreaElement>(null)
  const pendingList = useRef<AbortController | null>(null)
  const navigate = useNavigate()

  useEffect(() => {
    const controller = new AbortController()
    pendingList.current = controller
    api.trips(0, controller.signal).then(result => {
      setTrips(result.items); setPage(result); setListError('')
    }).catch(error => { if (!controller.signal.aborted) setListError(errorMessage(error)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => { controller.abort(); pendingList.current?.abort() }
  }, [reload])

  async function more() {
    const controller = new AbortController()
    pendingList.current = controller
    setLoading(true)
    try {
      const result = await api.trips(trips.length, controller.signal)
      setTrips(old => [...old, ...result.items]); setPage(result)
    } catch (error) {
      if (!controller.signal.aborted) setListError(errorMessage(error))
    } finally {
      if (!controller.signal.aborted) setLoading(false)
    }
  }

  async function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    await begin(false)
  }

  async function begin(guided: boolean) {
    if (lock.current || (loading && !page) || (!guided && !prompt.trim())) return
    setActiveMethod(guided ? 'guided' : 'chat')
    const city = guided ? guidedDestination.trim() : destination.trim()
    if (!city) {
      setStartError('Enter your destination city to start a trip.')
      return
    }
    lock.current = true
    setStarting(true); setStartError('')
    const initialText = prompt.trim()
    try {
      const trip = await api.create(city)
      if (guided) {
        navigate('/trips/' + trip.id + '?mode=guided')
        return
      }
      const state: DiscoveryLaunch = {}
      try {
        state.initialTurn = await api.send(trip.id, initialText)
        state.initialText = initialText
      } catch (error) {
        state.unsent = initialText
        state.launchError = errorMessage(error)
      }
      navigate('/trips/' + trip.id, { state })
    } catch (error) {
      setStartError(errorMessage(error))
    } finally {
      lock.current = false
      setStarting(false)
    }
  }

  return <main className="shell landing">
    <section className="home-intro" aria-labelledby="hero-title">
      <figure className="home-panorama">
        <img src="/amber-fort.jpg" alt="View across Amer Fort and its surrounding hills near Jaipur" fetchPriority="high" />
        <figcaption>Amer Fort, Rajasthan</figcaption>
      </figure>
      <div className="home-headline"><h1 id="hero-title">Your next adventure starts here.</h1>
        <p>Plan an India trip your way.</p></div>
      <div className="planning-choices">
        <article className="choice-chat"><MessageCircle size={26} aria-hidden="true" /><div>
          <h2>Plan with AI</h2><p>Describe your ideal trip. The assistant asks follow-up questions and helps you shape the plan.</p>
          <button type="button" className="button" onClick={() => setEntry('chat')}>Start conversation <ArrowRight size={18} /></button>
        </div></article>
        <article className="choice-guided"><ListChecks size={26} aria-hidden="true" /><div>
          <h2>Plan step by step</h2><p>Prefer a questionnaire? Pick your dates, budget and travel preferences at your own pace.</p>
          <button type="button" className="button" onClick={() => setEntry('guided')}>Start planning <ArrowRight size={18} /></button>
        </div></article>
      </div>
    </section>
    <Overlay title="Plan with AI" open={entry === 'chat'} close={() => setEntry(undefined)}>
        <form onSubmit={start} className="planner conversation-entry">
          <p>Describe your ideal trip. The assistant will ask follow-up questions before you review the plan.</p>
          <label className="prompt-label" htmlFor="plan-prompt">What kind of trip do you have in mind? <span className="required-mark" aria-hidden="true">*</span></label>
          <textarea id="plan-prompt" ref={planning} placeholder="A long weekend exploring Jaipur's architecture, travelling by train…" maxLength={1200} required value={prompt} onChange={e => setPrompt(e.target.value)} />
          <div className="planner-actions">
            <label className="entry-field">Destination city <span className="required-mark" aria-hidden="true">*</span>
              <input placeholder="e.g. Jaipur, Rajasthan" required maxLength={120} value={destination} onChange={e => setDestination(e.target.value)} />
            </label>
            <button className="button primary" disabled={starting || (loading && !page)}>Send trip idea <ArrowRight size={17} /></button>
          </div>
          {starting && activeMethod === 'chat' && <Loading>Starting your trip…</Loading>}
          {startError && activeMethod === 'chat' && <Notice>{startError}</Notice>}
        </form>
        <div className="examples"><span>Try an idea</span>{examples.map(({icon: Icon, ...example}) =>
          <button type="button" key={example.label} onClick={() => { setPrompt(example.prompt); setDestination(example.destination); planning.current?.focus() }}>
            <Icon size={15} />{example.label}
          </button>)}</div>
    </Overlay>
    <Overlay title="Guided questionnaire" open={entry === 'guided'} close={() => setEntry(undefined)}>
        <form className="planner guided-entry" onSubmit={event => { event.preventDefault(); void begin(true) }}>
          <p>Choose your travel details in four short steps, then review them together.</p>
          <div className="planner-actions">
            <label className="entry-field">Destination <span className="required-mark" aria-hidden="true">*</span>
              <input placeholder="e.g. Gokarna, Karnataka" required maxLength={120} value={guidedDestination} onChange={e => setGuidedDestination(e.target.value)} />
            </label>
            <button className="button primary" disabled={starting || (loading && !page)}>Open questionnaire <ArrowRight size={17} /></button>
          </div>
          {starting && activeMethod === 'guided' && <Loading>Opening your questionnaire…</Loading>}
          {startError && activeMethod === 'guided' && <Notice>{startError}</Notice>}
        </form>
    </Overlay>
    <section className="trip-section" id="trips" aria-labelledby="trip-list-title">
      <div className="section-heading"><div><h2 id="trip-list-title">My trips</h2><p>Pick up where you left off on this browser.</p></div>
        <button className="button secondary" type="button" onClick={() => { document.getElementById('hero-title')?.scrollIntoView(); document.querySelector<HTMLButtonElement>('.choice-chat button')?.focus() }}><Plus size={17} /> New trip</button></div>
      {listError && <Notice>{listError} <button className="text-button" onClick={() => { setLoading(true); setReload(n => n + 1) }}>Try again</button></Notice>}
      {loading && <Loading>Loading your trips…</Loading>}
      {trips.length > 0 && <div className="trip-grid">{trips.map(trip => <TripCard key={trip.id} trip={trip} />)}</div>}
      {!loading && !listError && trips.length === 0 && <div className="empty panel"><div className="icon-tile"><Compass size={24} /></div><div><h3>No trips yet</h3><p>Start a trip above and it will appear here.</p></div></div>}
      {!loading && page && trips.length < page.total && <button className="button secondary more" onClick={more}>Load more trips <ArrowDown size={16} /></button>}
    </section>
    <footer className="site-footer"><span>Traveller AI</span><span><a href="https://commons.wikimedia.org/wiki/File:Panorama_of_Amber_Fort.jpg">Amer Fort photo by Slyronit (CC BY-SA 4.0)</a> ? <a href="https://commons.wikimedia.org/wiki/File:Om_beach_Gokarna.JPG">Om Beach photo by Axis of eran (CC0)</a> ? Hawa Mahal photo by <a href="https://commons.wikimedia.org/wiki/File:Hawa_Mahal_2011.jpg">Marcin Białek</a> · <a href="https://creativecommons.org/licenses/by-sa/4.0/">CC BY-SA 4.0</a></span></footer>
  </main>
}
function TripCard({ trip }: { trip: Trip }) {
  const requirements = trip.status === 'legacy_needs_review' ? undefined : trip.requirements
  const name = trip.status === 'legacy_needs_review' ? trip.legacy_requirements.destination : trip.requirements.destination
  const dates = requirements?.travel_dates
  const date = (value: string) => new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeZone: 'UTC' }).format(new Date(value + 'T00:00:00Z'))
  const timing = dates?.precision === 'exact' ? date(dates.start_date)
    : dates?.precision === 'window' ? date(dates.earliest_start) + ' – ' + date(dates.latest_start)
    : dates?.precision === 'month' ? new Intl.DateTimeFormat('en-IN', { year: 'numeric', month: 'long', timeZone: 'UTC' }).format(new Date(Date.UTC(dates.year, dates.month - 1))) : ''
  const status = trip.status === 'confirmed' ? 'Confirmed' : trip.status === 'draft' ? 'Draft' : 'Needs review'
  return <Link className="trip-card panel" to={'/trips/' + trip.id}>
    <div className={'trip-art' + (/^jaipur(?:,|$)/i.test(name) ? ' jaipur-art' : /^gokarna(?:,|$)/i.test(name) ? ' gokarna-art' : '')}><span className="trip-status">{status}</span><MapPin size={26} aria-hidden="true" /></div>
    <div className="trip-card-copy"><h3>{name}</h3>
      {requirements?.origin && <p>From {requirements.origin}</p>}
      <ul className="trip-meta">
        {(timing || requirements?.duration_days) && <li><CalendarDays size={14} />{[timing, requirements?.duration_days && requirements.duration_days + (requirements.duration_days === 1 ? ' day' : ' days')].filter(Boolean).join(' · ')}</li>}
        {requirements?.travellers && <li><Users size={14} />{requirements.travellers} {requirements.travellers === 1 ? 'traveller' : 'travellers'}</li>}
        {requirements?.budget && <li>{new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 }).format(Number(requirements.budget.amount))} group budget</li>}
      </ul>
      <span className="trip-open">{trip.status === 'draft' ? 'Resume planning' : 'Open trip'} <ArrowRight size={16} /></span>
    </div>
  </Link>
}

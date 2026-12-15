import { ArrowDown, ArrowRight, Compass, MapPin, Plus, TrainFront, Waves, MountainSnow } from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, errorMessage } from './api'
import type { Trip, TripPage, Turn } from './contracts'
import { Loading, Notice } from './ui'

const examples = [
  { destination: 'Jaipur, Rajasthan', label: 'Jaipur by train', icon: TrainFront, prompt: 'Plan a four-day trip to Jaipur from Delhi for two people travelling by train, with a budget of ₹25,000.' },
  { destination: 'Gokarna, Karnataka', label: 'Gokarna coast', icon: Waves, prompt: 'Plan a relaxed three-day trip to Gokarna from Bengaluru for two people by bus, with a budget of ₹18,000.' },
  { destination: 'Manali, Himachal Pradesh', label: 'A Manali escape', icon: MountainSnow, prompt: 'Plan a five-day trip to Manali from Chandigarh with mountain views, easy walks and a private room.' },
]
export type DiscoveryLaunch = { initialTurn?: Turn; initialText?: string; unsent?: string; launchError?: string }

export function Landing() {
  const [prompt, setPrompt] = useState('')
  const [destination, setDestination] = useState('')
  const [startError, setStartError] = useState('')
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
    if (!destination.trim()) {
      setStartError('Enter your destination city to start a trip.')
      return
    }
    lock.current = true
    setStarting(true); setStartError('')
    const initialText = prompt.trim()
    try {
      const trip = await api.create(destination.trim())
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
    <section className="hero" aria-labelledby="hero-title">
      <div className="hero-copy">
        <p className="eyebrow"><span /> YOUR INDIA TRIP PLANNER</p>
        <h1 id="hero-title">Where to <em>next?</em></h1>
        <p className="hero-description">Tell us how you want to travel. We’ll help shape your ideas into an itinerary with routes, places to visit and a budget you can review.</p>
        <form onSubmit={start} className="planner">
          <label className="prompt-label" htmlFor="plan-prompt">Trip ideas <span className="required-mark" aria-hidden="true">*</span> <small>For chat only</small></label>
          <textarea id="plan-prompt" ref={planning} placeholder="Describe the trip you have in mind…" maxLength={1200} required value={prompt} onChange={e => setPrompt(e.target.value)} />
          <div className="planner-actions">
            <label className="destination-input"><MapPin size={17} /><span>Destination <b className="required-mark" aria-hidden="true">*</b></span>
              <input placeholder="e.g. Jaipur, Rajasthan" required maxLength={120} value={destination} onChange={e => setDestination(e.target.value)} />
            </label>
          </div>
          <p className="form-key"><span className="required-mark">*</span> Required for the selected path</p>
          <div className="discovery-options">
            <button className="button primary" disabled={starting || (loading && !page)} >Describe your trip in chat <ArrowRight size={17} /></button>
            <button type="button" className="button secondary" disabled={starting || (loading && !page)} onClick={() => void begin(true)}>Plan step by step <ArrowRight size={17} /></button>
          </div>
        </form>
        {starting && <Loading>Starting your trip?</Loading>}
        {startError && <Notice>{startError}</Notice>}
        <div className="examples"><span>Try an idea</span>{examples.map(({icon: Icon, ...example}) =>
          <button type="button" key={example.label} onClick={() => { setPrompt(example.prompt); setDestination(example.destination); planning.current?.focus() }}>
            <Icon size={15} />{example.label}
          </button>)}</div>
      </div>
      <figure className="hero-photo">
        <img src="/jaipur.jpg" alt="The pink sandstone facade of Hawa Mahal in Jaipur" fetchPriority="high" />
        <figcaption><MapPin size={17} /><div><strong>Hawa Mahal</strong><span>Jaipur, Rajasthan</span></div></figcaption>
      </figure>
    </section>
    <section className="trip-section" id="trips" aria-labelledby="trip-list-title">
      <div className="section-heading"><div><h2 id="trip-list-title">My trips</h2><p>Pick up where you left off on this browser.</p></div>
        <button className="button secondary" type="button" onClick={() => planning.current?.focus()}><Plus size={17} /> New trip</button></div>
      {listError && <Notice>{listError} <button className="text-button" onClick={() => { setLoading(true); setReload(n => n + 1) }}>Try again</button></Notice>}
      {loading && <Loading>Loading your trips…</Loading>}
      {trips.length > 0 && <div className="trip-grid">{trips.map(trip => <TripCard key={trip.id} trip={trip} />)}</div>}
      {!loading && !listError && trips.length === 0 && <div className="empty panel"><div className="icon-tile"><Compass size={24} /></div><div><h3>No trips yet</h3><p>Start a trip above and it will appear here.</p></div></div>}
      {!loading && page && trips.length < page.total && <button className="button secondary more" onClick={more}>Load more trips <ArrowDown size={16} /></button>}
    </section>
    <footer className="site-footer"><span>Traveller AI</span><span>Photo by <a href="https://commons.wikimedia.org/wiki/File:Hawa_Mahal_2011.jpg">Marcin Białek</a> · <a href="https://creativecommons.org/licenses/by-sa/4.0/">CC BY-SA 4.0</a></span></footer>
  </main>
}
function TripCard({ trip }: { trip: Trip }) {
  const name = trip.status === 'legacy_needs_review' ? trip.legacy_requirements.destination : trip.requirements.destination
  const origin = trip.status === 'legacy_needs_review' ? undefined : trip.requirements.origin
  return <Link className="trip-card panel" to={'/trips/' + trip.id}>
    <div className="icon-tile"><MapPin size={21} /></div><div><h3>{name}</h3><p>{origin ? 'From ' + origin + ' · ' : ''}{trip.status === 'confirmed' ? 'Confirmed' : trip.status === 'draft' ? 'Draft' : 'Needs review'}</p></div><ArrowRight className="trip-arrow" size={18} />
  </Link>
}

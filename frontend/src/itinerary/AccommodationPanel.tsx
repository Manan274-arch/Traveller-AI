import { useEffect, useRef, useState, type ReactNode } from 'react'
import { BedDouble, ExternalLink } from 'lucide-react'
import { api } from '../api'
import type { Property } from '../contracts'
import { Loading, Notice, Overlay } from '../ui'
import { WorkspaceForm } from './WorkspaceForm'
import { ExpenseSummary } from './BudgetPanel'
import { publicLink, rupees, workspaceError, type SavedItinerary, type Save } from './workspaceData'

function PropertyCard({ property, children }: { property: Property; children?: ReactNode }) {
  const links = [
    ['Property website', property.website], ['Check prices', property.booking_url], ['Search for this stay', property.search_url],
  ] as const
  const source = publicLink(property.source?.url)
  return <article className="property-card">
    <div className="property-art" aria-hidden="true"><BedDouble size={34} /></div>
    <div><h3>{property.name}</h3><p>{property.address || 'Address unavailable'}</p>
      {property.preference_evidence?.map(item => <p key={item} className="small-note">{item}</p>)}
      {property.indicative_room_low != null && property.indicative_room_high != null
        ? <p className="property-rate">{rupees(property.indicative_room_low)}–{rupees(property.indicative_room_high)} / night <small>Published estimate</small></p>
        : null}
      {publicLink(property.suitability_url) && <a href={publicLink(property.suitability_url)!.href} target="_blank" rel="noopener noreferrer">Stay evidence</a>}
      {Object.values(property.hard_requirements ?? {}).includes('unverified') && <p className="small-note">Check whether the property meets your must-have requirements.</p>}
      <div className="property-links">{links.map(([title, raw]) => {
        const url = publicLink(raw)
        return url && <a key={title} href={url.href} target="_blank" rel="noopener noreferrer">{title} <ExternalLink size={12} /></a>
      })}</div>
      {children}
      {source && <small>Source <a href={source.href} target="_blank" rel="noopener noreferrer">{property.source?.attribution || source.hostname}</a></small>}
    </div>
  </article>
}

export function AccommodationPanel({ id, snapshot, save, readOnly, editing }: { id: string; snapshot: SavedItinerary; save: Save; readOnly: boolean; editing: boolean }) {
  const plan = snapshot.itinerary
  const prefs = plan.requirements.accommodation
  const booked = plan.requirements.existing_bookings?.filter(item => item.kind === 'accommodation') ?? []
  const [discoveries, setDiscoveries] = useState<Property[]>([])
  const [choice, setChoice] = useState<Property>()
  const [discoveryVersion, setDiscoveryVersion] = useState<number>()
  const [expires, setExpires] = useState<number>()
  const [feedback, setFeedback] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const lock = useRef(false)
  useEffect(() => {
    if (!expires) return
    const timer = window.setTimeout(() => {
      setDiscoveries([]); setExpires(undefined); setFeedback('The additional results expired. You can search again.')
    }, Math.max(0, expires - Date.now()))
    return () => window.clearTimeout(timer)
  }, [expires])
  async function discover() {
    if (lock.current || readOnly || editing) return
    lock.current = true; setBusy(true); setFeedback(''); setError('')
    try {
      const result = await api.accommodation(id)
      if (result.gaps.includes('quota_exhausted') || result.gaps.includes('rate_limited')) {
        setError('Accommodation search has reached its limit. Try again later.')
      } else if (result.gaps.includes('accommodation_follow_up_unavailable')) {
        setError('Accommodation search is temporarily unavailable or its usage limit was reached. Try again later.')
      } else if (result.gaps.length && !result.gaps.includes('no_new_accommodation_candidates')) {
        setError('Additional stays are unavailable for this trip right now.')
      } else if (!result.candidates.length) setFeedback('No new map listings were found. You can still browse nearby hotels using the links below.')
      else {
        setDiscoveries(old => [...new Map([...(discoveryVersion === snapshot.version ? old : []), ...result.candidates].map(property => [property.provider_id, property])).values()])
        setDiscoveryVersion(snapshot.version)
        setExpires(Date.now() + 30 * 60 * 1000)
        setFeedback('More stays found. Your selected stay is unchanged.')
      }
    } catch (failure) { setError(workspaceError(failure)) }
    finally { lock.current = false; setBusy(false) }
  }
  const additional = !readOnly && discoveryVersion === snapshot.version ? discoveries : []
  const options = [...new Map([...(plan.accommodation_alternatives ?? []), ...additional].map(property => [property.provider_id, property])).values()]
  const estimate = plan.budget.expenses.find(expense => expense.component === 'accommodation')
  const nights = prefs?.stay_nights ?? Math.max(0, (plan.requirements.duration_days ?? 1) - 1)
  const rooms = prefs?.room_count ?? Math.ceil((plan.requirements.travellers ?? 1) / 2)
  const count = plan.requirements.travellers ?? 1
  const stayQuery = [prefs?.category?.replaceAll('_', ' '), 'hotels near', plan.requirements.destination, 'India'].filter(Boolean).join(' ')
  const mapsSearch = 'https://www.google.com/maps/search/?api=1&query=' + encodeURIComponent(stayQuery)
  const bookingSearch = 'https://www.google.com/search?q=' + encodeURIComponent(stayQuery + ' booking')
  return <section className="workspace-topic" aria-label="Accommodation">
    <header className="stay-heading"><div><h2>Your stay</h2><p>{booked.length || plan.accommodation ? "Compare your stay and other options." : "Explore nearby stays and choose one that works for you."}</p></div>
      <div className="stay-facts">
        <span>{count} {count === 1 ? 'traveller' : 'travellers'}</span>
        {nights > 0 && !(prefs?.room_type === 'shared' && prefs?.room_count == null) && <span>{rooms} {rooms === 1 ? 'room' : 'rooms'}{prefs?.room_count == null ? ' (assumed)' : ''}</span>}
        <span>{nights} {nights === 1 ? 'night' : 'nights'}{prefs?.stay_nights == null ? ' (assumed)' : ''}</span>
        {nights > 0 && plan.budget.allocations?.accommodation != null && <span>{rupees(Math.round(Number(plan.budget.allocations.accommodation) / nights))} nightly group target</span>}
      </div>
    </header>
    {prefs?.category && <p className="small-note">Requested stay category: {{ budget: 'Budget', mid_range: 'Mid-range', premium: 'Premium' }[prefs.category]}</p>}
    <div className={'stay-overview' + (!booked.length && !plan.accommodation ? ' no-selected-stay' : '')}>
    {(!!booked.length || !!plan.accommodation) && <section className="panel topic-panel selected-stay" aria-label="Selected stay">
      {booked.length ? <div><strong>Existing booking</strong><ul>{booked.map(item => <li key={item.id}>{item.label}</li>)}</ul>
        {!plan.accommodation && <p>Transfers start at the first verified visit when the booked stay has no verified location.</p>}</div>
        : plan.accommodation ? <PropertyCard property={plan.accommodation} /> : null}
      <p className="small-note">{[
        prefs?.room_type === 'private' ? 'Private room' : prefs?.room_type === 'shared' ? 'Shared room' : '',
      ].filter(Boolean).join(' · ')}</p>
    </section>}
    <section className="panel topic-panel stay-cost"><h2>{estimate?.status === 'confirmed' ? 'Recorded stay expense' : 'Estimated accommodation cost'}</h2>
      <ExpenseSummary expense={estimate} />
      <p>For the whole group · {nights} {nights === 1 ? 'night' : 'nights'}{estimate?.status !== 'confirmed' ? ' · ' + (prefs?.category?.replaceAll('_', ' ') ?? 'mid-range') + ' stay' : ''}</p>
    </section>
    </div>
    {nights > 0 && <p className="tab-disclaimer">The accommodation estimate is for your chosen stay category, not a quote for a specific property. Check availability, room requirements and actual prices before booking.</p>}
    <section className="panel topic-panel alternative-stays"><h2>{booked.length || plan.accommodation ? "Other stays" : "Stays to consider"}</h2>
      {nights === 0 && !booked.length && <p>No overnight accommodation needed for this trip.</p>}
      {!options.length && nights > 0 && <div className="stay-empty-state"><BedDouble size={27} /><div><h3>{plan.accommodation ? 'No other verified listings yet' : 'No mapped stays found yet'}</h3><p>There may still be suitable accommodation nearby. Search the wider area or browse booking options.</p></div></div>}
      <div className="property-list">{options.map(property =>
        <PropertyCard key={property.provider_id} property={property}>
          {!readOnly && plan.accommodation?.provider_id !== property.provider_id && <button type="button"
            className="button secondary compact" aria-haspopup="dialog" disabled={editing || busy} onClick={event => { event.currentTarget.focus(); setChoice(property) }}>
            {plan.accommodation ? "Review this stay" : "Choose this stay"}
          </button>}
        </PropertyCard>)}</div>
      {!readOnly && choice && <Overlay title={(plan.accommodation ? 'Switch to ' : 'Choose ') + choice.name + '?'} open close={() => setChoice(undefined)}>
        <PropertyCard property={choice} /><p>We will check the updated schedule before saving.</p>
        {options.some(property => property.provider_id === choice.provider_id) ?
          <WorkspaceForm busy={editing || busy} label="Confirm stay change" success="Stay updated." submit={async () => {
            await save(() => api.refine(id, snapshot.version, { kind: 'replace_accommodation', alternative_id: choice.provider_id }))
            setChoice(undefined); setFeedback('Stay updated.')
          }}><button type="button" className="text-button" onClick={() => setChoice(undefined)}>Cancel</button></WorkspaceForm>
          : <Notice>This option expired. Find more stays to choose again.</Notice>}
      </Overlay>}
      {nights > 0 && <div className="stay-search-actions">
        {!readOnly && <button className="button secondary" disabled={busy || editing} onClick={() => void discover()}>{busy ? 'Looking for stays…' : 'Find more stays'}</button>}
        <a className="button secondary" href={mapsSearch} target="_blank" rel="noopener noreferrer">Browse hotels on Maps <ExternalLink size={15} /></a>
        <a className="button secondary" href={bookingSearch} target="_blank" rel="noopener noreferrer">Search booking options <ExternalLink size={15} /></a>
      </div>}
      {busy && <Loading>Looking for additional accommodation…</Loading>}
      {error && <Notice>{error}</Notice>}
      {feedback && <p className="success-feedback" role="status">{feedback}</p>}
      {additional.length > 0 && <p className="small-note">Additional results are temporary and expire after 30 minutes.</p>}
    </section>
  </section>
}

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
      <p className="small-note">Property price and budget fit are unverified.</p>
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
      } else if (!result.candidates.length) setFeedback('No additional stays were found.')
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
  return <section className="workspace-topic" aria-label="Accommodation">
    <header className="stay-heading"><div><h2>Your stay</h2><p>Compare the selected stay and other options in {plan.requirements.destination}.</p></div>
      <div className="stay-facts">
        <span>{plan.requirements.travellers} travellers</span>
        {prefs?.room_count != null && <span>{prefs.room_count} {prefs.room_count === 1 ? 'room' : 'rooms'}</span>}
        {prefs?.stay_nights != null && <span>{prefs.stay_nights} {prefs.stay_nights === 1 ? 'night' : 'nights'}</span>}
        {!!prefs?.stay_nights && plan.budget.allocations.accommodation != null && <span>{rupees(Math.round(Number(plan.budget.allocations.accommodation) / prefs.stay_nights))} nightly group target</span>}
      </div>
    </header>
    {prefs?.category && <p className="small-note">Requested stay category: {{ budget: 'Budget', mid_range: 'Mid-range', premium: 'Premium' }[prefs.category]}</p>}
    <div className="stay-overview">
    <section className="panel topic-panel selected-stay" aria-label="Selected stay">
      {plan.accommodation ? <PropertyCard property={plan.accommodation} /> : <p>No accommodation was selected for this itinerary.</p>}
      <p className="small-note">{[
        prefs?.room_type === 'private' ? 'Private room' : prefs?.room_type === 'shared' ? 'Shared room' : '',
      ].filter(Boolean).join(' · ')}</p>
    </section>
    <section className="panel topic-panel stay-cost"><h2>Group accommodation cost</h2>
      <p>{estimate?.status === 'confirmed' ? 'Your recorded accommodation expense.' :
        'This is a category-level estimate when available. It does not establish the price of the selected property.'}</p>
      <ExpenseSummary expense={estimate} />
      <p className="small-note">Availability and property prices should be checked with the property or booking provider.</p>
    </section>
    </div>
    <section className="panel topic-panel alternative-stays"><h2>Other stays</h2>
      {!options.length && <p>No alternatives are currently listed.</p>}
      <div className="property-list">{options.map(property =>
        <PropertyCard key={property.provider_id} property={property}>
          {!readOnly && plan.accommodation?.provider_id !== property.provider_id && <button type="button"
            className="button secondary compact" aria-haspopup="dialog" disabled={editing || busy} onClick={event => { event.currentTarget.focus(); setChoice(property) }}>
            Review this stay
          </button>}
        </PropertyCard>)}</div>
      {!readOnly && choice && <Overlay title={'Switch to ' + choice.name + '?'} open close={() => setChoice(undefined)}>
        <PropertyCard property={choice} /><p>We will check the updated schedule before saving.</p>
        {options.some(property => property.provider_id === choice.provider_id) ?
          <WorkspaceForm busy={editing || busy} label="Confirm stay change" success="Stay updated." submit={async () => {
            await save(() => api.refine(id, snapshot.version, { kind: 'replace_accommodation', alternative_id: choice.provider_id }))
            setChoice(undefined); setFeedback('Stay updated.')
          }}><button type="button" className="text-button" onClick={() => setChoice(undefined)}>Cancel</button></WorkspaceForm>
          : <Notice>This option expired. Find more stays to choose again.</Notice>}
      </Overlay>}
      {!readOnly && <>
        <button className="button secondary" disabled={busy || editing} onClick={() => void discover()}>{busy ? 'Looking for stays…' : 'Find more stays'}</button>
        {busy && <Loading>Looking for additional accommodation…</Loading>}
        {error && <Notice>{error}</Notice>}
        {feedback && <p className="success-feedback" role="status">{feedback}</p>}
        {additional.length > 0 && <p className="small-note">Additional results are temporary and expire after 30 minutes.</p>}
      </>}
    </section>
  </section>
}

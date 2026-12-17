import { LocalUsageFields, hasLocalUsage } from '../LocalUsageFields'
import { useRef, useState } from 'react'
import { Bus, CarFront, ExternalLink, MapPin, Plane, TrainFront } from 'lucide-react'
import { api } from '../api'
import type { Journey, LocalUsage, VehicleCosts } from '../contracts'
import { ExpenseSummary } from './BudgetPanel'
import { LocalModeChange } from './PlanChanges'
import { WorkspaceForm } from './WorkspaceForm'
import { publicLink, type SavedItinerary, type Save } from './workspaceData'

const modeLabel = (mode: string | null | undefined) => ({
  own_car: 'Own car', hired_taxi: 'Taxi', no_preference: 'No preference', auto_rickshaw: 'Auto rickshaw',
  public_transport: 'Public transport', train: 'Train', walking: 'Walking', bus: 'Bus', flight: 'Flight',
  rental_car: 'Rental car', rental_scooter: 'Rental scooter',
}[mode ?? ''] ?? 'Mode not specified')
const indiaTime = (value: string) => new Intl.DateTimeFormat('en-IN', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata',
}).format(new Date(value))
const distance = (metres: number) => (metres / 1000).toLocaleString('en-IN', { maximumFractionDigits: 1 }) + ' km'

export function TransportPanel({ id, snapshot, save, busy, readOnly = false }: { id: string; snapshot: SavedItinerary; save: Save; busy: boolean; readOnly?: boolean }) {
  const plan = snapshot.itinerary
  const req = plan.requirements
  const vehicle = req.transport?.vehicle
  const journeys = plan.intercity ?? []
  const vehicleFields = useRef<HTMLDivElement>(null)
  const useCar = !!vehicle && (vehicle.use_locally || journeys.some(journey => journey.mode === 'own_car')
    || req.transport?.intercity?.outbound?.mode === 'own_car' || req.transport?.intercity?.return?.mode === 'own_car')
  const litreBased = !['cng', 'electric', 'other'].includes(vehicle?.fuel_type ?? '')
  const expense = (component: 'local_transport' | 'outbound_intercity' | 'return_intercity') => plan.budget.expenses.find(item => item.component === component)
  const localLegs = plan.days.flatMap(day => day.routes).filter(leg => leg.travel.profile === 'driving-car' && leg.travel.status === 'verified_network' && leg.travel.distance_m != null)
  const localDistance = localLegs.reduce((total, leg) => total + (leg.travel.distance_m ?? 0), 0)
  function journeyCard(side: Journey['direction']) {
    const journey = journeys.find(item => item.direction === side)
    const mode = journey?.mode ?? (side === 'outbound' ? req.transport?.intercity?.outbound?.mode : req.transport?.intercity?.return?.mode)
    const from = side === 'outbound' ? req.origin : req.destination
    const to = side === 'outbound' ? req.destination : req.origin
    const url = publicLink(journey?.booking_url)
    const bookings = req.existing_bookings?.filter(item => item.kind === 'intercity' && item.direction === side) ?? []
    const metres = journey?.road_route?.status === 'verified_network' ? journey.road_route.distance_m : null
    const ModeIcon = mode === 'flight' ? Plane : mode === 'bus' ? Bus : mode === 'train' ? TrainFront : CarFront
    return <section className={'panel journey-card journey-' + side}>
      <header><ModeIcon size={23} /><h2>{side === 'outbound' ? 'Journey there' : 'Journey back'}</h2><span>{modeLabel(mode)}</span></header>
      <div className="journey-body">
      <div className="journey-line"><strong><MapPin size={17} />{from || 'Origin unknown'}</strong><ModeIcon size={19} /><strong>{to || 'Destination unknown'}<MapPin size={17} /></strong></div>
      {!journey?.departs_at && !journey?.arrives_at && req.travel_dates?.precision === 'exact' && <p className="small-note">Trip {side === 'outbound' ? 'starts' : 'ends'} {plan.days[side === 'outbound' ? 0 : plan.days.length - 1]?.date ?? 'on a date to be confirmed'}. Departure and arrival times are unconfirmed.</p>}
      <p>{journey?.estimated_minutes != null ? (journey.duration_basis === 'approximate_flight' ? 'Approximate time in the air: ' : 'Indicative journey time: ') +
        (journey.estimated_minutes >= 60 ? Math.floor(journey.estimated_minutes / 60) + 'h ' : '') +
        (journey.estimated_minutes % 60 || journey.estimated_minutes < 60 ? journey.estimated_minutes % 60 + 'min' : '') :
        'Journey time not available — check the provider.'}</p>
      {journey?.departs_at && <p>Recorded departure {indiaTime(journey.departs_at)} (IST)</p>}
      {journey?.arrives_at && <p>Recorded arrival {indiaTime(journey.arrives_at)} (IST)</p>}
      {metres != null && <p>Verified road distance {distance(metres)}</p>}
      {metres != null && mode === 'own_car' && litreBased && Number(vehicle?.mileage_km_per_litre) > 0 &&
        <p>Indicative fuel use {(metres / 1000 / Number(vehicle!.mileage_km_per_litre)).toFixed(1)} L, using your mileage</p>}
      <ExpenseSummary expense={expense(side === 'outbound' ? 'outbound_intercity' : 'return_intercity')} />
      {bookings.length > 0 && <p>Saved bookings: {bookings.map(item => item.label).join(', ')}</p>}
      {url && <a className="topic-link" href={url.href} target="_blank" rel="noopener noreferrer">{journey?.link_type === 'booking' ? 'Open booking provider' : 'Search for options'} <ExternalLink size={14} /></a>}
      {plan.evidence.filter(item => journey?.evidence_ids.includes(item.id)).map(item => {
        const source = publicLink(item.source_url)
        return source && <p key={item.id} className="small-note"><a className="topic-link" href={source.href} target="_blank" rel="noopener noreferrer">{source.hostname} <ExternalLink size={12} /></a></p>
      })}
      </div>
    </section>
  }
  return <section className="workspace-topic" aria-label="Transportation">
    <div className="budget-heading"><div><h2>Your journeys</h2><p>Intercity travel and getting around {req.destination}.</p></div></div>
    <p className="tab-disclaimer">Actual prices and schedules may differ. {journeys.some(item => item.duration_basis === 'approximate_flight') && 'Approximate air times are distance-based, not confirmed direct flight services; allow for airport transfers, check-in and connections. '}Check your transport provider before travelling.</p>
    <div className="transport-grid">{journeyCard('outbound')}{(req.transport?.return_required || journeys.some(item => item.direction === 'return')) && journeyCard('return')}</div>
    <section className="panel topic-panel"><h2>Getting around locally</h2>
      <p>{[...(vehicle?.use_locally ? ['Own car'] : []), ...plan.local_modes.map(modeLabel)].join(', ') || (expense('local_transport')?.planning_rates?.length ? 'Walking and public transport assumed for budgeting' : 'Choose how you plan to get around')}</p>
      {vehicle?.use_locally && localLegs.length > 0 && <p>Mapped driving legs cover {distance(localDistance)}. This excludes trips without a network route.</p>}
      <ExpenseSummary expense={expense('local_transport')} />
      {!!req.existing_bookings?.some(item => item.kind === 'local_transport') &&
        <p>Saved bookings: {req.existing_bookings.filter(item => item.kind === 'local_transport').map(item => item.label).join(', ')}</p>}
      {plan.local_modes.includes('public_transport') && <p className="small-note">Driving routes on the map are road proxies. They do not confirm public transport services.</p>}
      {!readOnly && hasLocalUsage(req.transport) && <LocalUsageEditor key={snapshot.version}
        id={id} snapshot={snapshot} save={save} busy={busy} />}
      {!readOnly && <LocalModeChange key={snapshot.version} id={id} snapshot={snapshot} save={save} busy={busy} />}
    </section>
    {!readOnly && useCar && vehicle && <section className="panel topic-panel">
      <h2>Your driving costs</h2>
      <p>{vehicle.fuel_type ? 'Fuel type: ' + vehicle.fuel_type.replace(/^./, char => char.toUpperCase()).replace('Cng', 'CNG') : 'Fuel type not specified'}</p>
      <p>Update what you know. Unavailable fuel costs stay unknown.</p>
      <WorkspaceForm busy={busy} label="Save driving costs" success="Driving costs updated." submit={async () => {
        const values = Object.fromEntries(Array.from(vehicleFields.current!.querySelectorAll('input')).map(input => [input.name, input.value || null])) as VehicleCosts
        await save(() => api.vehicle(id, snapshot.version, values))
      }}>
        <div className="field-grid full" key={snapshot.version} ref={vehicleFields}>
          {litreBased && <>
            <label className="field">How far does your car travel on one litre? (km/L)<input name="mileage_km_per_litre" type="number" min="0.01" step="any" placeholder="e.g. 15" defaultValue={vehicle.mileage_km_per_litre ?? undefined} /></label>
            <label className="field">Fuel price (₹/L)<input name="fuel_price_inr_per_litre" type="number" min="0.01" step="any" placeholder="e.g. 100" defaultValue={vehicle.fuel_price_inr_per_litre ?? undefined} /></label>
          </>}
          <label className="field">Expected tolls (₹ total)<input name="tolls_inr" type="number" min="0" step="any" defaultValue={vehicle.tolls_inr ?? undefined} /></label>
          <label className="field">Expected parking (₹ total)<input name="parking_inr" type="number" min="0" step="any" defaultValue={vehicle.parking_inr ?? undefined} /></label>
        </div>
        <p className="small-note full">All fields are optional. Tolls and parking apply to the trip total for the vehicle.</p>
      </WorkspaceForm>
    </section>}
  </section>
}

function LocalUsageEditor({ id, snapshot, save, busy }: {
  id: string; snapshot: SavedItinerary; save: Save; busy: boolean
}) {
  const [usage, setUsage] = useState<LocalUsage>(snapshot.local_usage ?? {})
  return <details className="topic-disclosure"><summary>Change local travel estimates</summary>
    <WorkspaceForm busy={busy} label="Update local estimate" success="Local estimate updated."
      submit={() => save(() => api.refine(id, snapshot.version, { kind: 'local_usage', usage }))}>
      <LocalUsageFields transport={snapshot.itinerary.requirements.transport} usage={usage} change={setUsage} />
    </WorkspaceForm>
  </details>
}

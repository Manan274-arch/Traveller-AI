import { useState, type FormEvent, type ReactNode } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import type { Accommodation, Booking, Dates, FuelType, IntercityMode, LocalMode, Mode, Pace, Requirements, RequirementsPatch, Transport } from './contracts'
import { Field } from './ui'

const modes: Record<IntercityMode, string> = { train: 'Train', bus: 'Bus', flight: 'Flight', own_car: 'Own car', hired_taxi: 'Hired taxi', no_preference: 'No preference' }
const localModes: Record<LocalMode, string> = { walking: 'Walking', public_transport: 'Public transport', auto_rickshaw: 'Auto rickshaw', hired_taxi: 'Hired taxi', rental_car: 'Rental car', rental_scooter: 'Rental scooter' }
const fuels: Record<FuelType, string> = { petrol: 'Petrol', diesel: 'Diesel', cng: 'CNG', electric: 'Electric', other: 'Other' }
const pace: Record<Pace, string> = { relaxed: 'Relaxed', balanced: 'Balanced', fast: 'Fast' }
const categories = { budget: 'Budget', mid_range: 'Mid-range', premium: 'Premium' } as const
const strengths = { preferred: 'Preferred', required: 'Required' } as const
const rooms = { private: 'Private', shared: 'Shared' } as const
const yesNo = { yes: 'Yes', no: 'No' }
const emptyTransport: Transport = { return_required: null, intercity: null, local_modes: null, vehicle: null }
const emptyVehicle = { fuel_type: null, mileage_km_per_litre: null, fuel_price_inr_per_litre: null, use_locally: null, tolls_inr: null, parking_inr: null }
const emptyStay: Accommodation = { category: null, category_strength: 'preferred', room_type: null, room_type_strength: 'preferred', room_count: null, stay_nights: null }

function Choice<K extends string>({ label, options, value, change, empty = 'Not specified' }: {
  label: string; options: Partial<Record<K, string>>; value: K | null | undefined; change: (value: K | null) => void; empty?: string
}) {
  return <Field label={label}><select value={value ?? ''} onChange={e => change(e.target.value ? e.target.value as K : null)}>
    {empty && <option value="">{empty}</option>}{Object.entries(options).map(([key, label]) => <option key={key} value={key}>{String(label)}</option>)}
  </select></Field>
}

function Input({ label, value, change, type = 'text', min, step }: {
  label: string; value: string | number | null | undefined; change: (value: string) => void; type?: string; min?: number; step?: string
}) {
  return <Field label={label}><input type={type} min={min} step={step} value={value ?? ''} onChange={e => change(e.target.value)} /></Field>
}
const num = (value: string) => value === '' ? null : Number(value)
const words = (value: string) => value.split(/[,\n]/).map(item => item.trim()).filter(Boolean)
const pickBool = (value: string | null) => value === null ? null : value === 'yes'
const showBool = (value: boolean | null) => value === null ? null : value ? 'yes' : 'no'

function changed(previous: unknown, next: unknown): unknown {
  if (JSON.stringify(previous) === JSON.stringify(next)) return undefined
  if (previous && next && typeof previous === 'object' && typeof next === 'object' && !Array.isArray(previous) && !Array.isArray(next)) {
    const before = previous as Record<string, unknown>
    const after = next as Record<string, unknown>
    // A new date variant needs all its fields so the backend can replace the old variant.
    if ('precision' in after && before.precision !== after.precision) return next
    const entries = Object.entries(after).map(([key, value]) => [key, changed(before[key], value)] as const).filter(([, value]) => value !== undefined)
    return entries.length ? Object.fromEntries(entries) : undefined
  }
  return next
}

export function requirementsPatch(previous: Requirements, next: Requirements) {
  return (changed(previous, next) ?? {}) as RequirementsPatch
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return <fieldset className="editor-section"><legend>{title}</legend><div className="field-grid">{children}</div></fieldset>
}

const stages = ['Trip essentials', 'Budget and transportation', 'Preferences and bookings', 'Review and confirmation']

export function RequirementsEditor({ initial, save, cancel, busy, guide }: {
  initial: Requirements; save: (patch: RequirementsPatch) => void; cancel: () => void; busy: boolean
  guide?: { review: (draft: Requirements) => ReactNode; confirm: (patch: RequirementsPatch) => void;
    switchToChat: (patch: RequirementsPatch) => void; canConfirm: (draft: Requirements) => boolean }
}) {
  const [draft, setDraft] = useState(initial)
  const [step, setStep] = useState(0)
  const t = draft.transport ?? emptyTransport
  const stay = draft.accommodation ?? emptyStay
  const vehicle = t.vehicle ?? emptyVehicle
  const dates = draft.travel_dates
  const put = <K extends keyof Requirements>(key: K, value: Requirements[K]) => setDraft(old => ({ ...old, [key]: value }))
  const transport = (value: Partial<Transport>) => put('transport', { ...t, ...value })
  const lodging = (value: Partial<Accommodation>) => put('accommodation', { ...stay, ...value })
  const car = (value: Partial<typeof vehicle>) => transport({ vehicle: { ...vehicle, ...value } })
  const budget = (value: Partial<NonNullable<Requirements['budget']>>) => put('budget', { amount: '', currency: 'INR', reserve_rate: null, ...draft.budget, ...value })
  const mode = (direction: 'outbound' | 'return', value: Mode | null) => transport({ intercity: { outbound: null, return: null, ...t.intercity, [direction]: value } })
  const updateBooking = (index: number, value: Booking) => put('existing_bookings', (draft.existing_bookings ?? []).map((item, i) => i === index ? value : item))
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (guide) {
      if (step === stages.length - 1 && guide.canConfirm(draft)) guide.confirm(requirementsPatch(initial, draft))
    } else save(requirementsPatch(initial, draft))
  }

  const usingCar = !!t.vehicle || t.intercity?.outbound?.mode === 'own_car' || t.intercity?.return?.mode === 'own_car'
  return <form className="editor" onSubmit={submit} noValidate={Boolean(guide)}>
    {guide && <nav aria-label="Questionnaire steps"><ol className="questionnaire-steps">
      {stages.map((title, index) => <li key={title} aria-current={index === step ? 'step' : undefined}>
        <span>{index + 1}</span>{title}
      </li>)}
    </ol></nav>}
    <div hidden={Boolean(guide) && step !== 0}>
    <Section title={guide ? stages[0] : 'Trip basics'}>
      <Input label="Origin" value={draft.origin} change={v => put('origin', v || null)} />
      <Field label="Destination"><input required value={draft.destination} onChange={e => put('destination', e.target.value)} /></Field>
      <Input label="Duration in days" type="number" min={1} value={draft.duration_days} change={v => put('duration_days', num(v))} />
      <Input label="Number of travellers" type="number" min={1} value={draft.travellers} change={v => put('travellers', num(v))} />
      <Choice<Dates['precision']> label="Date preference" options={{ exact: 'Exact start date', month: 'Month and year', window: 'Possible start date range' }} value={dates?.precision}
        change={v => put('travel_dates', v === 'exact' ? { precision: v, start_date: '' } : v === 'month' ? { precision: v, year: 0, month: 0 } : v === 'window' ? { precision: v, earliest_start: '', latest_start: '' } : null)} />
      {dates?.precision === 'exact' && <Input label="Start date" type="date" value={dates.start_date} change={start_date => put('travel_dates', { ...dates, start_date })} />}
      {dates?.precision === 'month' && <>
        <Input label="Year" type="number" min={1} value={dates.year || ''} change={v => put('travel_dates', { ...dates, year: Number(v) })} />
        <Choice label="Month" options={Object.fromEntries(Array.from({length: 12}, (_, i) => [String(i + 1), new Intl.DateTimeFormat('en-IN', {month: 'long'}).format(new Date(2025, i, 1))]))} value={dates.month ? String(dates.month) : null} change={v => put('travel_dates', { ...dates, month: Number(v) })} />
      </>}
      {dates?.precision === 'window' && <>
        <Input label="Earliest possible start" type="date" value={dates.earliest_start} change={earliest_start => put('travel_dates', { ...dates, earliest_start })} />
        <Input label="Latest possible start" type="date" value={dates.latest_start} change={latest_start => put('travel_dates', { ...dates, latest_start })} />
      </>}
    </Section>
    </div><div hidden={Boolean(guide) && step !== 1}>
    <Section title="Group budget">
      <Input label="Total budget (₹)" type="number" min={0} step="0.01" value={draft.budget?.amount} change={amount => amount ? budget({ amount }) : put('budget', null)} />
      <Input label="Contingency (%)" type="number" min={0} step="0.01" value={draft.budget?.reserve_rate != null ? Math.round(Number(draft.budget.reserve_rate) * 10000) / 100 : null} change={v => budget({ reserve_rate: v === '' ? null : String(Number(v) / 100) })} />
    </Section>
    <Section title="Transport">
      <Choice label="Return journey needed?" options={yesNo} value={showBool(t.return_required)} change={v => transport({ return_required: pickBool(v), ...(v === 'no' && t.intercity && { intercity: { ...t.intercity, return: null } }) })} />
      {(['outbound', ...(t.return_required !== false ? ['return'] : [])] as const).map(dir => {
        const direction = dir as 'outbound' | 'return'
        const selection = t.intercity?.[direction]
        const label = direction === 'outbound' ? 'Outbound' : 'Return'
        return <div className="paired" key={dir}>
          <Choice label={label + ' mode'} options={modes} value={selection?.mode} change={v => mode(direction, v ? { mode: v, strength: selection?.strength ?? 'preferred' } : null)} />
          {selection && <Choice label={label + ' flexibility'} options={strengths} value={selection.strength} empty="" change={v => mode(direction, { ...selection, strength: v ?? 'preferred' })} />}
        </div>
      })}
      <div className="full"><span className="field-title">Local transportation</span><div className="checks">{Object.entries(localModes).map(([key, value]) =>
        <label key={key}><input type="checkbox" checked={t.local_modes?.includes(key as LocalMode) ?? false} onChange={e => transport({ local_modes: e.target.checked ? [...(t.local_modes ?? []), key as LocalMode] : (t.local_modes ?? []).filter(v => v !== key) })} />{value}</label>)}</div></div>
      {!usingCar && <button type="button" className="text-button full" onClick={() => transport({ vehicle: emptyVehicle })}>Add vehicle details</button>}
      {usingCar && <>
        <Choice label="Fuel type" options={fuels} value={vehicle.fuel_type} change={fuel_type => car({ fuel_type, ...(['electric', 'cng', 'other'].includes(fuel_type ?? '') && { mileage_km_per_litre: null, fuel_price_inr_per_litre: null }) })} />
        <Choice label="Use vehicle locally?" options={yesNo} value={showBool(vehicle.use_locally)} change={v => car({ use_locally: pickBool(v) })} />
        {!['electric', 'cng', 'other'].includes(vehicle.fuel_type ?? '') && <>
          <Input label="Mileage (km/L)" type="number" min={0} step="any" value={vehicle.mileage_km_per_litre} change={v => car({ mileage_km_per_litre: v || null })} />
          <Input label="Fuel price (₹/L)" type="number" min={0} step="any" value={vehicle.fuel_price_inr_per_litre} change={v => car({ fuel_price_inr_per_litre: v || null })} />
        </>}
        <Input label="Tolls (₹)" type="number" min={0} step="any" value={vehicle.tolls_inr} change={v => car({ tolls_inr: v || null })} />
        <Input label="Parking (₹)" type="number" min={0} step="any" value={vehicle.parking_inr} change={v => car({ parking_inr: v || null })} />
        {t.vehicle && <button type="button" className="text-button full" onClick={() => transport({ vehicle: null })}>Clear vehicle details</button>}
      </>}
    </Section>
    </div><div hidden={Boolean(guide) && step !== 2}>
    <Section title="Accommodation">
      <Choice label="Category" options={categories} value={stay.category} change={category => lodging({ category })} />
      {stay.category && <Choice label="Category flexibility" options={strengths} value={stay.category_strength} change={v => lodging({ category_strength: v ?? 'preferred' })} empty="" />}
      <Choice label="Room type" options={rooms} value={stay.room_type} change={room_type => lodging({ room_type })} />
      {stay.room_type && <Choice label="Room flexibility" options={strengths} value={stay.room_type_strength} change={v => lodging({ room_type_strength: v ?? 'preferred' })} empty="" />}
      <Input label="Number of rooms" type="number" min={1} value={stay.room_count} change={v => lodging({ room_count: num(v) })} />
      <Input label="Stay nights" type="number" min={0} value={stay.stay_nights} change={v => lodging({ stay_nights: num(v) })} />
    </Section>
    <Section title="Preferences and constraints">
      <Choice label="Pace" options={pace} value={draft.preferences.pace} change={pace => put('preferences', { ...draft.preferences, pace })} />
      <Input label="Comfort preferences" value={draft.preferences.comfort} change={v => put('preferences', { ...draft.preferences, comfort: v || null })} />
      <label className="field full"><span>Interests (comma separated)</span><input defaultValue={draft.preferences.interests.join(', ')} onChange={e => put('preferences', { ...draft.preferences, interests: words(e.target.value) })} /></label>
      <label className="field full"><span>Hard constraints (one per line)</span><textarea rows={2} defaultValue={draft.hard_constraints.join('\n')} onChange={e => put('hard_constraints', words(e.target.value))} /></label>
      <label className="field full"><span>Other notes (one per line)</span><textarea rows={2} defaultValue={draft.preferences.notes.join('\n')} onChange={e => put('preferences', { ...draft.preferences, notes: words(e.target.value) })} /></label>
      <div className="full"><span className="field-title">Spending priorities</span><div className="checks">
        {Object.entries({ accommodation: 'Accommodation', intercity_transport: 'Intercity travel', local_transport: 'Local travel', food: 'Food' }).map(([key, value]) =>
          <label key={key}><input type="checkbox" checked={draft.preferences.spending_priorities.includes(key)} onChange={e => put('preferences', { ...draft.preferences, spending_priorities: e.target.checked ? [...draft.preferences.spending_priorities, key] : draft.preferences.spending_priorities.filter(v => v !== key) })} />{value}</label>)}
      </div></div>
    </Section>
    <Section title="Existing bookings">
      <div className="full booking-actions">
        {draft.existing_bookings === null && <button type="button" className="button secondary" onClick={() => put('existing_bookings', [])}>I have no bookings</button>}
        {draft.existing_bookings?.length === 0 && <span>No bookings recorded.</span>}
        <button type="button" className="button secondary" onClick={() => put('existing_bookings', [...(draft.existing_bookings ?? []), newBooking('accommodation')])}><Plus size={15} /> Add booking</button>
      </div>
      {draft.existing_bookings?.map((entry, index) => <BookingEditor key={entry.id} booking={entry} change={v => updateBooking(index, v)}
        remove={() => put('existing_bookings', (draft.existing_bookings ?? []).filter(item => item.id !== entry.id))} />)}
    </Section>
    </div>
    {guide && step === 3 && <section aria-label={stages[3]}>{guide.review(draft)}</section>}
    {guide ? <div className="editor-actions wizard-actions">
      <button type="button" className="text-button" disabled={busy} onClick={() => guide.switchToChat(requirementsPatch(initial, draft))}>Save and switch to chat</button>
      <div className="wizard-nav">
        {step > 0 && <button type="button" className="button secondary" disabled={busy} onClick={() => setStep(n => n - 1)}>Back</button>}
        {step < 3 ? <button type="button" className="button primary" disabled={busy} onClick={() => setStep(n => n + 1)}>Continue</button>
          : <button className="button primary" disabled={busy || !guide.canConfirm(draft)}>{busy ? 'Saving...' : 'Confirm requirements'}</button>}
      </div>
    </div> : <div className="editor-actions"><button type="button" className="button secondary" onClick={cancel} disabled={busy}>Cancel</button><button className="button primary" disabled={busy}>{busy ? 'Saving...' : 'Save changes'}</button></div>}
  </form>
}

function newBooking(kind: Booking['kind'], id: string = crypto.randomUUID(), label = ''): Booking {
  if (kind === 'intercity') return { id, label, kind, direction: 'outbound', mode: 'train', departs_at: null, arrives_at: null }
  if (kind === 'local_transport') return { id, label, kind, scheduled_at: null }
  return { id, label, kind, check_in: null, check_out: null }
}
const istInput = (value: string | null) => value ? new Date(Date.parse(value) + 330 * 60000).toISOString().slice(0, 16) : ''
const istValue = (value: string) => value ? value + '+05:30' : null

function BookingEditor({ booking, change, remove }: { booking: Booking; change: (value: Booking) => void; remove: () => void }) {
  return <div className="full field-grid booking">
    <Choice label="Booking type" options={{ accommodation: 'Accommodation', intercity: 'Intercity transport', local_transport: 'Local transport' }} value={booking.kind} empty="" change={kind => { if (kind) change(newBooking(kind, booking.id, booking.label)) }} />
    <Field label="Booking name"><input required value={booking.label} onChange={e => change({ ...booking, label: e.target.value })} /></Field>
    {booking.kind === 'accommodation' && <>
      <Input label="Check-in" type="date" value={booking.check_in} change={v => change({ ...booking, check_in: v || null })} />
      <Input label="Check-out" type="date" value={booking.check_out} change={v => change({ ...booking, check_out: v || null })} />
    </>}
    {booking.kind === 'intercity' && <>
      <Choice label="Journey direction" options={{ outbound: 'Outbound', return: 'Return' }} value={booking.direction} empty="" change={v => { if (v) change({ ...booking, direction: v }) }} />
      <Choice label="Booked mode" options={{ train: 'Train', bus: 'Bus', flight: 'Flight', hired_taxi: 'Hired taxi' }} value={booking.mode} empty="" change={v => { if (v) change({ ...booking, mode: v }) }} />
      <Input label="Departure (IST)" type="datetime-local" value={istInput(booking.departs_at)} change={v => change({ ...booking, departs_at: istValue(v) })} />
      <Input label="Arrival (IST)" type="datetime-local" value={istInput(booking.arrives_at)} change={v => change({ ...booking, arrives_at: istValue(v) })} />
    </>}
    {booking.kind === 'local_transport' && <Input label="Scheduled time (IST)" type="datetime-local" value={istInput(booking.scheduled_at)} change={v => change({ ...booking, scheduled_at: istValue(v) })} />}
    <button type="button" className="text-button full" onClick={remove}><Trash2 size={15} /> Remove booking</button>
  </div>
}

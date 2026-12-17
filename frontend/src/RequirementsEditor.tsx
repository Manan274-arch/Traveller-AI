import { createContext, useContext, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { ArrowRight, Bus, Car, Plane, Plus, TrainFront, Trash2 } from 'lucide-react'
import { ApiError, errorMessage } from './api'
import type { Accommodation, Booking, Dates, FuelType, IntercityMode, LocalMode, Pace, Requirements, RequirementsPatch, Transport } from './contracts'

const modes: Record<IntercityMode, string> = { train: 'Train', bus: 'Bus', flight: 'Flight', own_car: 'My own car', hired_taxi: 'Taxi', no_preference: 'Help me decide' }
const journeyModes = Object.fromEntries(Object.entries(modes).filter(([mode]) => mode !== 'no_preference')) as Partial<Record<IntercityMode, string>>
const indiaToday = () => new Date(Date.now() + 330 * 60_000).toISOString().slice(0, 10)
export function journeyReviewErrors(r: Requirements): Record<string, string> {
  const errors: Record<string, string> = {}
  const outbound = r.transport?.intercity?.outbound?.mode
  const returning = r.transport?.intercity?.return?.mode
  const booked = r.existing_bookings?.filter(b => b.kind === 'intercity') ?? []
  const bookedThere = booked.some(b => b.kind === 'intercity' && b.direction === 'outbound')
  const bookedBack = booked.some(b => b.kind === 'intercity' && b.direction === 'return')
  const outboundKnown = !!outbound && outbound !== 'no_preference'
  if (!outboundKnown && !bookedThere) errors['transport.intercity.outbound.mode'] = 'Choose how you’ll get to your destination.'
  if (r.transport?.return_required && !bookedBack && (returning === 'no_preference' || (!returning && !outboundKnown && !bookedThere)))
    errors['transport.intercity.return.mode'] = 'Choose how you’ll travel back.'
  const dates = r.travel_dates
  const today = indiaToday()
  if (dates?.precision === 'exact' && dates.start_date && dates.start_date < today) errors['travel_dates.start_date'] = 'Choose today or a future date.'
  if (dates?.precision === 'month' && dates.year && dates.month && (String(dates.year).padStart(4, '0') + '-' + String(dates.month).padStart(2, '0')) < today.slice(0, 7))
    errors['travel_dates.month'] = 'Choose the current month or a future month.'
  if (dates?.precision === 'window' && dates.latest_start && dates.latest_start < today) errors['travel_dates.latest_start'] = 'Choose a date range that includes upcoming dates.'
  return errors
}
const localModes: Record<LocalMode, string> = { walking: 'Walking', public_transport: 'Public transport', auto_rickshaw: 'Auto rickshaw', hired_taxi: 'Taxi', rental_car: 'Rental car', rental_scooter: 'Rental scooter' }
const fuels: Record<FuelType, string> = { petrol: 'Petrol', diesel: 'Diesel', cng: 'CNG', electric: 'Electric', other: 'Other fuel' }
const pace: Record<Pace, string> = { relaxed: 'Relaxed — fewer stops, more downtime', balanced: 'Balanced — sightseeing with breaks', fast: 'Packed — fit in more stops' }
const yesNo = { yes: 'Yes', no: 'No' }
const emptyTransport: Transport = { return_required: null, intercity: null, local_modes: null, vehicle: null }
const emptyVehicle = { fuel_type: null, mileage_km_per_litre: null, fuel_price_inr_per_litre: null, use_locally: null, tolls_inr: null, parking_inr: null }
const emptyStay: Accommodation = { category: null, category_strength: 'preferred', room_type: null, room_type_strength: 'preferred', room_count: null, stay_nights: null }

const Issues = createContext<Record<string, string>>({})
type FieldProps = { name: string; label: string; required?: boolean; hint?: string }
function Control({ name, label, required, hint, children }: FieldProps & {
  children: (props: { id: string; name: string; 'aria-required': boolean; 'aria-invalid': boolean; 'aria-describedby'?: string }) => ReactNode
}) {
  const id = useId()
  const error = useContext(Issues)[name]
  return <div className="field" data-field={name}>
    <label htmlFor={id}>{label}{required && <span className="required-mark" aria-hidden="true"> *</span>}</label>
    {children({ id, name, 'aria-required': !!required, 'aria-invalid': !!error, 'aria-describedby': hint || error ? id + '-help' : undefined })}
    {(error || hint) && <small id={id + '-help'} className={error ? 'field-error' : 'field-hint'}>{error || hint}</small>}
  </div>
}

function Choice<K extends string>({ options, value, change, empty = 'No preference', ...field }: FieldProps & {
  options: Partial<Record<K, string>>; value: K | null | undefined; change: (value: K | null) => void; empty?: string
}) {
  return <Control {...field}>{props => <select {...props} value={value ?? ''} onChange={e => change(e.target.value ? e.target.value as K : null)}>
    {empty && <option value="">{empty}</option>}{Object.entries(options).map(([key, title]) => <option key={key} value={key}>{String(title)}</option>)}
  </select>}</Control>
}

function Input({ value, change, type = 'text', min, max, step, placeholder, ...field }: FieldProps & {
  value: string | number | null | undefined; change: (value: string) => void; type?: string; min?: number | string; max?: number; step?: string; placeholder?: string
}) {
  return <Control {...field}>{props => <input {...props} type={type} min={min} max={max} step={step}
    placeholder={placeholder} value={value ?? ''} onChange={e => change(e.target.value)} />}</Control>
}

const num = (value: string) => value === '' ? null : Number(value)
const words = (value: string) => value.split(/[,\n]/).map(item => item.trim()).filter(Boolean)
const pickBool = (value: string | null) => value === null ? null : value === 'yes'
const showBool = (value: boolean | null) => value === null ? null : value ? 'yes' : 'no'
const ownCar = (t: Transport) => t.intercity?.outbound?.mode === 'own_car' || t.intercity?.return?.mode === 'own_car'

function relevantTransport(t: Transport): Transport {
  const next = t.return_required === false && t.intercity?.return ? { ...t, intercity: { ...t.intercity, return: null } } : t
  // Omission preserves saved nested data on PATCH. A stale car must be explicitly cleared.
  return !ownCar(next) && next.vehicle && next.vehicle.use_locally !== true ? { ...next, vehicle: null } : next
}

function changed(previous: unknown, next: unknown): unknown {
  if (JSON.stringify(previous) === JSON.stringify(next)) return undefined
  if (previous && next && typeof previous === 'object' && typeof next === 'object' && !Array.isArray(previous) && !Array.isArray(next)) {
    const before = previous as Record<string, unknown>
    const after = next as Record<string, unknown>
    if ('precision' in after && before.precision !== after.precision) return next
    const entries = Object.entries(after).map(([key, value]) => [key, changed(before[key], value)] as const).filter(([, value]) => value !== undefined)
    return entries.length ? Object.fromEntries(entries) : undefined
  }
  return next
}

export function requirementsPatch(previous: Requirements, next: Requirements) {
  const normalized = next.transport ? { ...next, transport: relevantTransport(next.transport) } : next
  return (changed(previous, normalized) ?? {}) as RequirementsPatch
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return <fieldset className="editor-section"><legend>{title}</legend><div className="field-grid">{children}</div></fieldset>
}

function basicErrors(r: Requirements): Record<string, string> {
  const errors: Record<string, string> = {}
  const dates = r.travel_dates
  if (!r.origin?.trim()) errors.origin = 'Enter the city you will leave from.'
  if (!r.destination.trim()) errors.destination = 'Enter the city you want to visit.'
  if (!Number.isInteger(r.duration_days) || Number(r.duration_days) < 1 || Number(r.duration_days) > 14) errors.duration_days = 'Enter between 1 and 14 days.'
  if (!Number.isInteger(r.travellers) || Number(r.travellers) < 1) errors.travellers = 'Enter at least one traveller.'
  if (!(Number(r.budget?.amount) > 0)) errors['budget.amount'] = 'Enter a budget above ₹0 for the whole group.'
  if (!dates) errors['travel_dates.precision'] = 'Choose how precisely you know your dates.'
  if (dates?.precision === 'exact' && !dates.start_date) errors['travel_dates.start_date'] = 'Pick your first travel day.'
  if (dates?.precision === 'month' && !dates.month) errors['travel_dates.month'] = 'Choose a month.'
  if (dates?.precision === 'month' && (dates.year < 1 || dates.year > 9999)) errors['travel_dates.year'] = 'Enter the year you expect to travel.'
  if (dates?.precision === 'window') {
    if (!dates.earliest_start) errors['travel_dates.earliest_start'] = 'Pick the earliest day you could leave.'
    if (!dates.latest_start || dates.latest_start < dates.earliest_start) errors['travel_dates.latest_start'] = 'Pick a day on or after the earliest date.'
  }
  if (r.transport?.return_required == null) errors['transport.return_required'] = 'Choose a return trip or one-way trip.'
  if (r.transport && ownCar(r.transport) && r.transport.vehicle?.use_locally == null) errors['transport.vehicle.use_locally'] = 'Tell us whether you will also drive around the destination.'
  if (r.existing_bookings == null) errors.existing_bookings = 'Tell us whether anything is already booked.'
  return { ...errors, ...journeyReviewErrors(r) }
}

export function formErrors(error: unknown) {
  const fields: Record<string, string> = {}
  if (error instanceof ApiError) {
    for (const issue of error.issues) {
      const path = (issue.loc ?? []).filter(key => key !== 'body' && key !== 'requirements').map(String)
      const message = issue.msg ?? ''
      if (path[0] === 'travel_dates' && ['exact', 'month', 'window'].includes(path[1])) path.splice(1, 1)
      if (path[0] === 'transport' && /own-car|vehicle requirements/i.test(message)) {
        fields['transport.vehicle.use_locally'] = 'Choose whether you will drive your own car at the destination, or remove the car details.'
      } else if (path[0] === 'transport' && /one-way|return booking/i.test(message)) {
        fields['transport.return_required'] = 'The return setting conflicts with a saved booking or return preference. Review both.'
      } else if (path.length) {
        const key = path.join('.')
        const local = message.replace(/^Value error,\s*/i, '').replace(/check_out/g, 'Check-out').replace(/check_in/g, 'check-in').replace(/latest_start/g, 'Latest start date').replace(/earliest_start/g, 'earliest start date')
        fields[key] = issue.type === 'missing' ? 'Please fill in this field.'
          : issue.type === 'enum' || issue.type === 'literal_error' ? 'Choose one of the options shown.'
          : key === 'duration_days' ? 'Enter between 1 and 14 days.'
          : key === 'travellers' ? 'Enter a valid number of people travelling.'
          : issue.type?.startsWith('date_') ? 'Choose a valid date.'
          : local || 'Review this answer and try again.'
      }
    }
  }
  const hasFields = Object.keys(fields).length > 0
  return { fields, notice: hasFields ? 'Check the highlighted details and try again.' :
    error instanceof ApiError && error.status === 422 ? 'These details could not be saved. Review the form and try again.' : errorMessage(error) }
}

type LocalCarChoice = 'automatic' | 'explicit' | null

function savedCarChoice(tripId: string, requirements: Requirements): LocalCarChoice {
  const transport = requirements.transport
  if (transport?.vehicle?.use_locally == null) return null
  try {
    if (transport.vehicle.use_locally && sessionStorage.getItem('traveller-auto-car:' + tripId) === JSON.stringify(transport)) {
      return 'automatic'
    }
  } catch { /* Treat the saved choice as explicit when storage is unavailable. */ }
  return 'explicit'
}

function rememberCarChoice(tripId: string, choice: LocalCarChoice, requirements: Requirements) {
  try {
    const key = 'traveller-auto-car:' + tripId
    if (choice === 'automatic' && requirements.transport?.vehicle?.use_locally) {
      sessionStorage.setItem(key, JSON.stringify(requirements.transport))
    } else sessionStorage.removeItem(key)
  } catch { /* The backend still owns the saved local transport choice. */ }
}

export function RequirementsEditor({ tripId, initial, save, cancel, switchToChat, failure }: {
  tripId: string; initial: Requirements; save: (patch: RequirementsPatch) => Promise<Requirements>; cancel?: () => void;
  switchToChat?: (patch: RequirementsPatch) => Promise<Requirements>; failure?: unknown
}) {
  const initiallyIntercityCar = initial.transport ? ownCar(initial.transport) : false
  const initiallyUnset = initiallyIntercityCar && initial.transport?.vehicle?.use_locally == null
  const [carChoice, setCarChoice] = useState<LocalCarChoice>(() =>
    initiallyUnset ? 'automatic' : savedCarChoice(tripId, initial))
  const [draft, setDraft] = useState(() => initiallyUnset ? {
    ...initial, transport: { ...initial.transport!, vehicle: { ...emptyVehicle, ...initial.transport?.vehicle, use_locally: true } },
  } : initial)
  const localOptions = useRef<HTMLDetailsElement>(null)
  const [errors, setErrors] = useState(() => failure ? formErrors(failure).fields : {})
  const [notice, setNotice] = useState(() => failure ? formErrors(failure).notice : '')
  const [busy, setBusy] = useState<'review' | 'chat' | null>(null)
  const lock = useRef(false)
  const form = useRef<HTMLFormElement>(null)
  const t = draft.transport ?? emptyTransport
  const stay = draft.accommodation ?? emptyStay
  const vehicle = t.vehicle ?? emptyVehicle
  const dates = draft.travel_dates
  const put = <K extends keyof Requirements>(key: K, value: Requirements[K]) => {
    setDraft(old => ({ ...old, [key]: value }))
    setErrors(old => Object.fromEntries(Object.entries(old).filter(([field]) => field.split('.')[0] !== key)))
  }
  function transport(value: Partial<Transport>, localCar?: boolean) {
    let next = relevantTransport({ ...t, ...value })
    if (localCar !== undefined) {
      setCarChoice('explicit')
      next = { ...next, vehicle: { ...emptyVehicle, ...next.vehicle, use_locally: localCar } }
    } else if (!ownCar(t) && ownCar(next)) {
      if (localOptions.current) localOptions.current.open = true
      if (next.vehicle?.use_locally == null) {
        const automatic = carChoice !== 'explicit'
        if (automatic) setCarChoice('automatic')
        next = { ...next, vehicle: { ...emptyVehicle, ...next.vehicle, use_locally: automatic } }
      }
    } else if (ownCar(t) && !ownCar(next) && carChoice === 'automatic') {
      setCarChoice(null)
      next = { ...next, vehicle: null }
    }
    put('transport', relevantTransport(next))
  }
  const lodging = (value: Partial<Accommodation>) => put('accommodation', { ...stay, ...value })
  const car = (value: Partial<typeof vehicle>) => transport({ vehicle: { ...vehicle, ...value } })
  const setMode = (direction: 'outbound' | 'return', mode: IntercityMode | null) => {
    const previous = t.intercity?.[direction]
    const followsOutbound = direction === 'outbound' && t.intercity?.return?.mode === previous?.mode
      && t.intercity?.return?.strength !== 'required'
    transport({ intercity: { outbound: null, return: null, ...t.intercity,
      ...(followsOutbound ? { return: null } : {}),
      [direction]: mode ? { mode, strength: previous?.mode === mode ? previous.strength : 'preferred' } : null } })
  }
  const setBookings = (value: Booking[] | null) => put('existing_bookings', value)
  const usingCar = ownCar(t) || t.vehicle?.use_locally === true
  const outboundMode = t.intercity?.outbound?.mode
  const returningMode = t.intercity?.return?.mode
  const returnOptions = Object.fromEntries(Object.entries(journeyModes).filter(([value]) => value !== outboundMode)) as Partial<Record<IntercityMode, string>>
  const timeValue = (minute?: number | null) => minute == null ? '' : String(Math.floor(minute / 60)).padStart(2, '0') + ':' + String(minute % 60).padStart(2, '0')
  const setSightseeingTime = (key: 'arrival_day_start_minute' | 'departure_day_end_minute', value: string) => {
    const [hours, minutes] = value.split(':').map(Number)
    put('preferences', { ...draft.preferences, [key]: value ? hours * 60 + minutes : null })
  }


  function focusError(fields: Record<string, string>) {
    requestAnimationFrame(() => {
      const keys = Object.keys(fields)
      const nodes = Array.from(form.current?.querySelectorAll<HTMLElement>('[data-field]') ?? [])
      const exact = nodes.find(node => keys.includes(node.dataset.field ?? ''))
      const related = nodes.find(node => keys.some(key => node.dataset.field?.startsWith(key + '.') || key.startsWith((node.dataset.field ?? '') + '.')))
      const control = (exact ?? related)?.querySelector<HTMLElement>('input,select,textarea,button')
      const target = control ?? form.current?.querySelector<HTMLElement>('.editor-feedback')
      if (!target) return
      for (let detail = target.closest('details'); detail; detail = detail.parentElement?.closest('details') ?? null) detail.open = true
      target.focus({ preventScroll: true })
      target.scrollIntoView?.({ block: 'center', behavior: 'auto' })
    })
  }

  async function submit(event: FormEvent<HTMLFormElement> | null, method: 'review' | 'chat') {
    event?.preventDefault()
    if (lock.current) return
    const task = method === 'chat' ? switchToChat : save
    if (!task) return
    const fields = method === 'review' ? basicErrors(draft) : {}
    for (const item of draft.existing_bookings ?? []) {
      if (item.kind === 'intercity' && item.mode === 'no_preference') fields['existing_bookings.' + item.id + '.mode'] = 'Choose the transport you booked.'
      if (!item.label.trim()) fields['existing_bookings.' + item.id + '.label'] = 'Enter a name for this booking.'
    }
    if (Object.keys(fields).length) {
      setErrors(fields); setNotice('Complete the highlighted details to continue.'); focusError(fields); return
    }
    lock.current = true
    setBusy(method); setNotice(''); setErrors({})
    try { rememberCarChoice(tripId, carChoice, await task(requirementsPatch(initial, draft))) }
    catch (error) {
      const info = formErrors(error)
      const formatted = Object.fromEntries(Object.entries(info.fields).map(([field, message]) => [
        field.replace(/^existing_bookings\.(\d+)\./, (_, index: string) => 'existing_bookings.' + draft.existing_bookings?.[Number(index)]?.id + '.'),
        message,
      ]))
      setErrors(formatted); setNotice(info.notice); focusError(formatted)
    } finally { lock.current = false; setBusy(null) }
  }

  return <Issues.Provider value={errors}><form className="editor compact-editor" ref={node => {
    form.current = node
    if (node && failure && !node.dataset.focused) {
      node.dataset.focused = 'true'
      focusError(formErrors(failure).fields)
    }
  }} onSubmit={event => void submit(event, 'review')} noValidate>
    <fieldset className="editor-inputs" disabled={!!busy}>
    <p className="form-key"><span className="required-mark">*</span> Required fields</p>
    <Section title="Trip essentials">
      <Input name="origin" label="Where are you leaving from?" required placeholder="e.g. Delhi" value={draft.origin} change={v => put('origin', v || null)} />
      <Input name="destination" label="Where are you going?" required placeholder="e.g. Jaipur, Rajasthan" value={draft.destination} change={v => put('destination', v)} />
      <Choice<Dates['precision']> name="travel_dates.precision" label="When would you like to travel?" required empty="Choose how well you know your dates"
        options={{ exact: 'I know my start date', month: 'I know the month and year', window: 'I can leave within a date range' }} value={dates?.precision}
        change={v => put('travel_dates', v === 'exact' ? { precision: v, start_date: '' } : v === 'month' ? { precision: v, year: 0, month: 0 } : v === 'window' ? { precision: v, earliest_start: '', latest_start: '' } : null)} />
      {dates?.precision === 'exact' && <Input name="travel_dates.start_date" label="First day of your trip" required type="date" min={indiaToday()} value={dates.start_date} change={start_date => put('travel_dates', { ...dates, start_date })} />}
      {dates?.precision === 'month' && <>
        <Choice name="travel_dates.month" label="Which month?" required empty="Choose a month" options={Object.fromEntries(Array.from({length: 12}, (_, i) => [String(i + 1), new Intl.DateTimeFormat('en-IN', {month: 'long'}).format(new Date(2025, i, 1))]))} value={dates.month ? String(dates.month) : null} change={v => put('travel_dates', { ...dates, month: Number(v) })} />
        <Input name="travel_dates.year" label="Which year?" required type="number" min={1} max={9999} placeholder="e.g. 2027" value={dates.year || ''} change={v => put('travel_dates', { ...dates, year: Number(v) })} />
      </>}
      {dates?.precision === 'window' && <>
        <Input name="travel_dates.earliest_start" label="Earliest day you could leave" required type="date" value={dates.earliest_start} change={earliest_start => put('travel_dates', { ...dates, earliest_start })} />
        <Input name="travel_dates.latest_start" label="Latest day you could leave" required type="date" min={indiaToday()} value={dates.latest_start} change={latest_start => put('travel_dates', { ...dates, latest_start })} />
      </>}
      <Input name="duration_days" label="How many days is the trip?" required type="number" min={1} max={14} placeholder="e.g. 4" hint="Include travel days. Up to 14 days." value={draft.duration_days} change={v => put('duration_days', num(v))} />
      <Input name="travellers" label="How many people are travelling?" required type="number" min={1} placeholder="e.g. 2" hint="Include yourself." value={draft.travellers} change={v => put('travellers', num(v))} />
      <Input name="budget.amount" label="What is your group budget (₹)?" required type="number" min={1} step="0.01" placeholder="e.g. 25000"
        hint="Total for everyone’s accommodation, transport and food. Excludes tickets, paid activities and personal spending."
        value={draft.budget?.amount} change={amount => put('budget', amount ? { amount, currency: 'INR', reserve_rate: draft.budget?.reserve_rate ?? null } : null)} />
      <Choice name="transport.return_required" label="Will you need a return journey?" required empty="Choose a trip type"
        options={{yes:'Yes — include the journey back',no:'No — this is a one-way trip'}} value={showBool(t.return_required)}
        change={v => transport({ return_required: pickBool(v) })} />
      <div className="full transport-options" role="group" aria-label="How would you like to get there?" data-field="transport.intercity.outbound.mode">
        <span className="field-title">How would you like to get there? <span className="required-mark">*</span></span>
        <div className="option-chips">{Object.entries(journeyModes).map(([value, title]) => {
          const Icon = { train: TrainFront, bus: Bus, flight: Plane, own_car: Car, hired_taxi: Car }[value]
          const selected = t.intercity?.outbound?.mode === value
          return <button type="button" key={value} aria-pressed={selected} onClick={() => setMode('outbound', value as IntercityMode)}>{Icon && <Icon size={16} />}{title}</button>
        })}</div>
        {errors['transport.intercity.outbound.mode'] && <small className="field-error">{errors['transport.intercity.outbound.mode']}</small>}
      </div>
      {t.return_required && <Choice name="transport.intercity.return.mode" label="How would you like to get back?" options={returnOptions}
        empty={outboundMode ? "Same as outbound (" + (journeyModes[outboundMode] ?? outboundMode) + ")" : "Choose a return mode"}
        value={returningMode === outboundMode ? null : returningMode} change={v => setMode('return', v)} />}
      <details className="personalise full">
        <summary>Arrival and departure day timing <small>Optional</small></summary>
        <div className="field-grid personal-fields">
          <Control name="preferences.arrival_day_start_minute" label="When can you start exploring on arrival day?" hint="Leave blank for a provisional 14:00 start if your arrival is unknown. Include time to reach town.">{props =>
            <input {...props} type="time" value={timeValue(draft.preferences.arrival_day_start_minute)} onChange={e => setSightseeingTime('arrival_day_start_minute', e.target.value)} />}</Control>
          {t.return_required && <Control name="preferences.departure_day_end_minute" label="Until what time can you explore on your last day?" hint="Leave blank for a provisional 13:00 finish (17:00 on same-day trips). Allow time for baggage and your journey back.">{props =>
            <input {...props} type="time" value={timeValue(draft.preferences.departure_day_end_minute)} onChange={e => setSightseeingTime('departure_day_end_minute', e.target.value)} />}</Control>}
          <p className="small-note full">Times are local. Recorded arrival and departure times still limit the sightseeing window.</p>
        </div>
      </details>
      <details className="personalise full" ref={localOptions} open={initiallyIntercityCar || undefined}>
        <summary>How would you get around locally? <small>Optional{vehicle.use_locally ? ' · My own car selected' : ''}</small></summary>
        <div className="personal-fields" data-field="transport.vehicle.use_locally">
          <small className="field-hint">Select any options that suit you. Leave them blank for no preference.</small>
          <div className="checks">
            <label><input type="checkbox" checked={vehicle.use_locally === true} onChange={e => transport({}, e.target.checked)} />My own car</label>
            {Object.entries(localModes).map(([key, value]) =>
              <label key={key}><input type="checkbox" checked={t.local_modes?.includes(key as LocalMode) ?? false}
                onChange={e => transport({ local_modes: e.target.checked ? [...(t.local_modes ?? []), key as LocalMode] : (t.local_modes ?? []).filter(v => v !== key) })} />{value}</label>)}
          </div>
          {carChoice === 'automatic' && vehicle.use_locally && <small className="field-hint">Selected because you’re driving to or from your destination. You can untick it.</small>}
        </div>
      </details>
      {usingCar && <>
        <details className="personalise full"><summary>Fuel and driving costs <small>Optional</small></summary><div className="field-grid personal-fields">
          <Choice name="transport.vehicle.fuel_type" label="What fuel does your car use?" empty="Leave unspecified" options={fuels} value={vehicle.fuel_type}
            change={fuel_type => car({ fuel_type, ...(['electric', 'cng', 'other'].includes(fuel_type ?? '') && { mileage_km_per_litre: null, fuel_price_inr_per_litre: null }) })} />
          {!['electric', 'cng', 'other'].includes(vehicle.fuel_type ?? '') && <>
            <Input name="transport.vehicle.mileage_km_per_litre" label="How far per litre?" hint="Kilometres per litre, if known." placeholder="e.g. 15" type="number" min={0} step="any" value={vehicle.mileage_km_per_litre} change={v => car({ mileage_km_per_litre: v || null })} />
            <Input name="transport.vehicle.fuel_price_inr_per_litre" label="Fuel price (₹ per litre)" placeholder="e.g. 100" type="number" min={0} step="any" value={vehicle.fuel_price_inr_per_litre} change={v => car({ fuel_price_inr_per_litre: v || null })} />
          </>}
          <Input name="transport.vehicle.tolls_inr" label="Expected tolls (₹ total)" type="number" min={0} step="any" value={vehicle.tolls_inr} change={v => car({ tolls_inr: v || null })} />
          <Input name="transport.vehicle.parking_inr" label="Expected parking (₹ total)" type="number" min={0} step="any" value={vehicle.parking_inr} change={v => car({ parking_inr: v || null })} />
        </div></details>
      </>}
      <Choice name="existing_bookings" label="Have you booked anything already?" required empty="Choose yes or no" hint="Include accommodation or transport."
        options={yesNo} value={draft.existing_bookings === null ? null : draft.existing_bookings.length ? 'yes' : 'no'}
        change={value => setBookings(value === 'yes' ? [newBooking('accommodation')] : value === 'no' ? [] : null)} />
    </Section>
    {!!draft.existing_bookings?.length && <Section title="Your bookings">
      {draft.existing_bookings.map((item, index) => <BookingEditor key={item.id} booking={item}
        change={v => setBookings(draft.existing_bookings!.map((booking, i) => i === index ? v : booking))}
        remove={() => setBookings(draft.existing_bookings!.filter(booking => booking.id !== item.id))} />)}
      <button type="button" className="button secondary" onClick={() => setBookings([...(draft.existing_bookings ?? []), newBooking('accommodation')])}><Plus size={15} /> Add another booking</button>
    </Section>}
    <details className="personalise"><summary>Personalise your trip <small>Optional</small></summary>
      <div className="personal-fields">
        <Section title="Budget preferences">
          <Input name="budget.reserve_rate" label="How much should we set aside for surprises (%)?" type="number" min={0} max={100} step="0.01"
            hint="We use 10% of the budget calculation if you leave this blank." placeholder="10" value={draft.budget?.reserve_rate == null ? null : Math.round(Number(draft.budget.reserve_rate) * 10000) / 100}
            change={value => put('budget', { currency: 'INR', amount: draft.budget?.amount ?? '', reserve_rate: value ? String(Number(value) / 100) : null })} />
        </Section>
        <Section title="Stay preferences">
          <Choice name="accommodation.category" label="What sort of stay suits you?" options={{budget:'Budget',mid_range:'Mid-range',premium:'Premium'}} value={stay.category} change={category => lodging({ category, ...(category === null && { category_strength: 'preferred' }) })} />
          <Choice name="accommodation.room_type" label="What room type suits you?" options={{private:'Private room',shared:'Shared room'}} value={stay.room_type} change={room_type => lodging({ room_type, ...(room_type === null && { room_type_strength: 'preferred' }) })} />
          <Input name="accommodation.room_count" label="How many rooms for the group?" placeholder="e.g. 1" type="number" min={1} value={stay.room_count} change={v => lodging({ room_count: num(v) })} />
          <Input name="accommodation.stay_nights" label="How many nights need a stay?" placeholder="e.g. 3" type="number" min={0} hint="Enter 0 if you won’t need accommodation." value={stay.stay_nights} change={v => lodging({ stay_nights: num(v), ...(v === '0' && { room_count: null }) })} />
        </Section>
        <Section title="How you like to travel">
          <Choice name="preferences.pace" label="How much would you like to fit into a day?" options={pace} value={draft.preferences.pace} change={pace => put('preferences', { ...draft.preferences, pace })} />
          <Control name="preferences.interests" label="What would you enjoy?" hint="Separate interests with commas.">{props => <input {...props}
            placeholder="e.g. architecture, local food, easy walks" defaultValue={draft.preferences.interests.join(', ')}
            onChange={e => put('preferences', { ...draft.preferences, interests: words(e.target.value) })} />}</Control>
          <div className="full"><span className="field-title">Where would you rather spend more?</span><div className="checks">
            {Object.entries({ accommodation: 'Stays', intercity_transport: 'Getting there and back', local_transport: 'Getting around', food: 'Food' }).map(([key, value]) =>
              <label key={key}><input type="checkbox" checked={draft.preferences.spending_priorities.includes(key)}
                onChange={e => put('preferences', { ...draft.preferences, spending_priorities: e.target.checked ? [...draft.preferences.spending_priorities, key] : draft.preferences.spending_priorities.filter(v => v !== key) })} />{value}</label>)}
          </div></div>
          <div className="full"><Control name="hard_constraints" label="What must this trip accommodate?" hint="Add accessibility needs or other must-haves, one per line.">{props =>
            <textarea {...props} rows={2} placeholder="e.g. Step-free access at every stop" defaultValue={draft.hard_constraints.join('\n')}
              onChange={e => put('hard_constraints', words(e.target.value))} />}</Control></div>
        </Section>
      </div>
    </details>
    </fieldset>
    <div className="editor-submit">
      {notice && <p className="editor-feedback" tabIndex={-1} role="alert">{notice}</p>}
      <div className="editor-actions wizard-actions">
        {switchToChat && <button type="button" className="text-button" disabled={!!busy} onClick={() => void submit(null, 'chat')}>{busy === 'chat' ? 'Saving…' : 'Save draft and switch to chat'}</button>}
        {cancel && <button type="button" className="button secondary" onClick={cancel} disabled={!!busy}>Cancel</button>}
        <button className="button primary" disabled={!!busy}>{busy === 'review' ? 'Saving your trip…' : 'Review my trip'}<ArrowRight size={16} /></button>
      </div>
    </div>
  </form></Issues.Provider>
}

function newBooking(kind: Booking['kind'], id: string = crypto.randomUUID(), label = ''): Booking {
  if (kind === 'intercity') return { id, label, kind, direction: 'outbound', mode: 'no_preference', departs_at: null, arrives_at: null }
  if (kind === 'local_transport') return { id, label, kind, scheduled_at: null }
  return { id, label, kind, check_in: null, check_out: null }
}
const istInput = (value: string | null) => value ? new Date(Date.parse(value) + 330 * 60000).toISOString().slice(0, 16) : ''
const istValue = (value: string) => value ? value + '+05:30' : null

function BookingEditor({ booking, change, remove }: { booking: Booking; change: (value: Booking) => void; remove: () => void }) {
  const field = (name: string) => 'existing_bookings.' + booking.id + '.' + name
  return <div className="full field-grid booking">
    <Choice name={field('kind')} label="What did you book?" required options={{ accommodation: 'A stay', intercity: 'Travel to or from the destination', local_transport: 'Transport at the destination' }} value={booking.kind} empty="" change={kind => { if (kind) change(newBooking(kind, booking.id, booking.label)) }} />
    <Input name={field('label')} label="Name of the booking" required placeholder="e.g. Hotel name or train number" value={booking.label} change={label => change({ ...booking, label })} />
    {booking.kind === 'accommodation' && <>
      <Input name={field('check_in')} label="Check-in date" type="date" value={booking.check_in} change={v => change({ ...booking, check_in: v || null })} />
      <Input name={field('check_out')} label="Check-out date" type="date" value={booking.check_out} change={v => change({ ...booking, check_out: v || null })} />
    </>}
    {booking.kind === 'intercity' && <>
      <Choice name={field('direction')} label="Which journey?" required options={{ outbound: 'Going there', return: 'Coming back' }} value={booking.direction} empty="" change={v => { if (v) change({ ...booking, direction: v }) }} />
      <Choice name={field('mode')} label="What mode did you book?" required options={{ train: 'Train', bus: 'Bus', flight: 'Flight', hired_taxi: 'Taxi' }} value={booking.mode === 'no_preference' ? null : booking.mode} empty="Choose a mode" change={v => { if (v) change({ ...booking, mode: v }) }} />
      <Input name={field('departs_at')} label="Departure (India time)" type="datetime-local" value={istInput(booking.departs_at)} change={v => change({ ...booking, departs_at: istValue(v) })} />
      <Input name={field('arrives_at')} label="Arrival (India time)" type="datetime-local" value={istInput(booking.arrives_at)} change={v => change({ ...booking, arrives_at: istValue(v) })} />
    </>}
    {booking.kind === 'local_transport' && <Input name={field('scheduled_at')} label="Pickup (India time)" type="datetime-local" value={istInput(booking.scheduled_at)} change={v => change({ ...booking, scheduled_at: istValue(v) })} />}
    <button type="button" className="text-button full" onClick={remove}><Trash2 size={15} /> Remove booking</button>
  </div>
}

import type { LocalUsage, Transport } from './contracts'

function paidModes(transport: Transport | null) {
  return transport?.vehicle?.use_locally ? [] : transport?.local_modes?.filter(mode => mode !== 'walking') ?? []
}

export function hasLocalUsage(transport: Transport | null) {
  const modes = paidModes(transport)
  return modes.length === 1 && ['public_transport', 'hired_taxi', 'rental_car', 'auto_rickshaw'].includes(modes[0])
}

export function LocalUsageFields({ transport, usage, change }: {
  transport: Transport | null; usage: LocalUsage; change: (usage: LocalUsage) => void
}) {
  const mode = paidModes(transport)[0]
  const quantity = (key: 'local_rides_per_traveller_per_day' | 'local_vehicle_rides_per_day' |
    'local_vehicle_km_per_day' | 'local_vehicle_packages_per_day' | 'local_vehicle_count',
    label: string, max: number, fractional = false) =>
    <label className="field">{label}<input type="number" min={fractional ? 0.01 : 1} max={max}
      step={fractional ? '0.01' : 1} value={usage[key] ?? ''} onChange={event => {
        const next = event.target.valueAsNumber
        if (Number.isFinite(next) && next > 0 && next <= max && (fractional || Number.isInteger(next))) {
          change({ ...usage, [key]: next })
        } else if (!event.target.value) change({ ...usage, [key]: key === 'local_vehicle_count' ? 1 : null })
      }} /></label>
  return <div className="field-grid full">
    <p className="small-note full">Optional planning quantities for the selected mode. Leave unknown quantities blank.</p>
    {mode === 'public_transport' ? <>
      <label className="field">Which public transport service will you use?
        <select value={usage.local_public_transport_service ?? ''} onChange={event => {
          const value = event.target.value
          change({ ...usage, local_public_transport_service: value === 'bus' || value === 'metro' ? value : null })
        }}><option value="">Undecided</option><option value="metro">Metro</option><option value="bus">Local bus</option></select>
      </label>
      {quantity('local_rides_per_traveller_per_day', 'Rides per traveller per day', 20)}
    </> : <>
      {quantity('local_vehicle_count', 'Vehicles for the group (defaults to one)', 20)}
      {quantity('local_vehicle_rides_per_day', 'Rides per vehicle per day', 20)}
      {quantity('local_vehicle_km_per_day', 'Kilometres per vehicle per day', 5000, true)}
      {mode !== 'auto_rickshaw' && quantity('local_vehicle_packages_per_day', 'Vehicle packages per day', 4)}
    </>}
  </div>
}

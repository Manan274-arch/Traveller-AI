export type Dates = { precision: 'exact'; start_date: string }
  | { precision: 'month'; year: number; month: number }
  | { precision: 'window'; earliest_start: string; latest_start: string }
export type Strength = 'preferred' | 'required'
export type IntercityMode = 'train' | 'bus' | 'flight' | 'own_car' | 'hired_taxi' | 'no_preference'
export type LocalMode = 'walking' | 'public_transport' | 'auto_rickshaw' | 'hired_taxi' | 'rental_car' | 'rental_scooter'
export type FuelType = 'petrol' | 'diesel' | 'cng' | 'electric' | 'other'
export type Pace = 'relaxed' | 'balanced' | 'fast'
export type Mode = { mode: IntercityMode; strength: Strength }
export type Transport = {
  return_required: boolean | null
  intercity: { outbound: Mode | null; return: Mode | null } | null
  local_modes: LocalMode[] | null
  vehicle: { fuel_type: FuelType | null; mileage_km_per_litre: string | null; fuel_price_inr_per_litre: string | null;
    use_locally: boolean | null; tolls_inr: string | null; parking_inr: string | null } | null
}
export type Accommodation = { category: 'budget' | 'mid_range' | 'premium' | null; category_strength: Strength;
  room_type: 'private' | 'shared' | null; room_type_strength: Strength; room_count: number | null; stay_nights: number | null }
export type Booking = { id: string; label: string } & (
  { kind: 'accommodation'; check_in: string | null; check_out: string | null } |
  { kind: 'intercity'; direction: 'outbound' | 'return'; mode: IntercityMode; departs_at: string | null; arrives_at: string | null } |
  { kind: 'local_transport'; scheduled_at: string | null }
)
export type Requirements = { destination: string; origin: string | null; duration_days: number | null;
  travel_dates: Dates | null; travellers: number | null; budget: { amount: string; currency: 'INR'; reserve_rate: string | null } | null;
  transport: Transport | null; accommodation: Accommodation | null; existing_bookings: Booking[] | null;
  preferences: { interests: string[]; pace: Pace | null; comfort: string | null; spending_priorities: string[]; notes: string[] };
  hard_constraints: string[] }
type PartialFields<T> = T extends unknown[] ? T : T extends object ? { [K in keyof T]?: PartialFields<T[K]> } : T
export type RequirementsPatch = PartialFields<Requirements>
export type Trip = { id: string; created_at: string; updated_at: string } & (
  { status: 'draft' | 'confirmed'; requirements: Requirements } |
  { status: 'legacy_needs_review'; legacy_requirements: { destination: string }; review_reasons: string[] }
)
export type TripPage = { items: Trip[]; limit: number; offset: number; total: number }
export type Message = { id: string; role: 'user' | 'assistant'; text: string; created_at: string; interaction: Record<string, unknown> }
export type Turn = { status: string; reply: string; missing: string[]; saved: string[];
  rejected: { field: string; reason: string }[]; trip: Trip }
export type RunOutcome = { status: string; version?: number | null; detail?: string; issues?: { code: string; detail: string }[];
  destination_resolution?: { status: string; candidates: { city: string; region: string; county?: string | null }[] } }
export type Run = { id: string; status: 'queued' | 'running' | 'completed' | 'failed'; stages: string[]; outcome: RunOutcome | null }
export type ItineraryResult = { status: 'generated' | 'budget_incomplete'; version: number; itinerary: { requirements: Requirements } }

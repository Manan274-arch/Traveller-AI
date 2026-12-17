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
  preferences: { arrival_day_start_minute?: number | null; departure_day_end_minute?: number | null; interests: string[]; pace: Pace | null; comfort: string | null; spending_priorities: string[]; notes: string[] };
  hard_constraints: string[]; confirmed_expenses?: ConfirmedExpense[] }
type PartialFields<T> = T extends unknown[] ? T : T extends object ? { [K in keyof T]?: PartialFields<T[K]> } : T
export type RequirementsPatch = PartialFields<Requirements>
export type Trip = { id: string; created_at: string; updated_at: string } & (
  { status: 'draft' | 'confirmed'; requirements: Requirements } |
  { status: 'legacy_needs_review'; legacy_requirements: { destination: string }; review_reasons: string[] }
)
export type TripPage = { items: Trip[]; limit: number; offset: number; total: number }
export type Message = { id: string; role: 'user' | 'assistant'; text: string; created_at: string; interaction: Record<string, unknown> }
export type Turn = { status: string; reply: string; missing: string[]; saved: string[];
  rejected: { field: string; reason: string; stage?: string }[]; trip: Trip; itinerary_version?: number | null }
export type RunOutcome = { status: string; version?: number | null; detail?: string; issues?: { code: string; detail: string }[];
  local_usage?: LocalUsage | null
  location_field?: "origin" | "destination" | null
  destination_resolution?: { status: string; candidates: { city: string; region: string; county?: string | null }[] } }
export type Run = { id: string; status: 'queued' | 'running' | 'completed' | 'failed'; stages: string[]; outcome: RunOutcome | null }
export type Point = [longitude: number, latitude: number]
export type Attraction = { id: string; name: string; point: Point | null; description: string | null
  visit_minutes: number; duration_estimated: boolean; opens_minute: number | null; closes_minute: number | null; evidence_ids: string[] }
export type Activity = { kind: 'visit' | 'meal' | 'buffer' | 'transfer'; title: string
  start_minute: number; end_minute: number; attraction: Attraction | null }
export type Travel = { status: 'verified_network' | 'matrix_only' | 'straight_line_only' | 'unresolved'
  profile: 'foot-walking' | 'driving-car'; distance_m: number | null; duration_s: number | null; geometry: Point[] | null }
export type RouteLeg = { origin_id: string; destination_id: string; travel: Travel; attribution: string | null }
export type ItineraryDay = { number: number; date: string | null; theme: string; activities: Activity[]; routes: RouteLeg[] }
export type Evidence = { id: string; source_url: string; attribution: string; retrieved_at: string; claim: string }
export type Category = 'accommodation' | 'intercity_transport' | 'local_transport' | 'food'
export type Component = 'accommodation' | 'outbound_intercity' | 'return_intercity' | 'local_transport' | 'food'
export type ConfirmedExpense = { id: string; category: Category; component: Component; direction?: 'outbound' | 'return' | null
  booking_id?: string | null; amount: string; coverage: 'partial' | 'full' }
export type PlanningRate = { component: Component
  unit: 'per_room_night' | 'per_bed_night' | 'per_traveller_day' | 'per_meal' | 'per_traveller_direction' | 'per_ride' | 'per_vehicle_day' | 'per_vehicle_direction' | 'per_litre'
  low: string; high: string; currency: 'INR'; fuel_type?: 'petrol' | 'diesel' | null
  meal_type?: string | null; local_service?: string | null; assumption: string }
export type Expense = { component: Component; status: 'estimated' | 'confirmed' | 'partial' | 'unknown' | 'not_applicable'
  low: string | null; high: string | null; confirmed: string; evidence_ids: string[]; assumptions: string[]; missing_inputs?: string[]
  provenance?: 'source_backed' | 'ai_estimate' | 'user_confirmed' | 'mixed' | 'unknown' | 'not_applicable' | null
  planning_rates?: PlanningRate[] }
export type Budget = { total: string; contingency_rate: string; planned_spending: string; reserved_budget: string
  allocations: Record<Category, string>; expenses: Expense[]; confirmed_total: string; remaining_budget: string
  known_low: string; known_high: string; estimated_high: string | null; complete: boolean
  assessment: 'within_budget' | 'potential_overrun' | 'over_budget' | 'incomplete'; allocation_conflicts?: Category[]; uses_contingency?: boolean
  contains_ai_estimates?: boolean; assessment_basis?: 'source_backed' | 'indicative_ai' | 'incomplete' | 'legacy_unclassified' }
export type Property = { preference_evidence?: string[]; indicative_room_low?: string | null
  indicative_room_high?: string | null; suitability_url?: string | null; provider_id: string; name: string; point: Point | null; address: string | null
  website?: string | null; booking_url?: string | null; search_url?: string | null
  source?: { url: string; attribution: string; retrieved_at: string }; hard_requirements?: Record<string, 'unverified' | 'supported'> }
export type Journey = { direction: 'outbound' | 'return'; mode: string | null; estimated_minutes: number | null
  duration_basis?: 'source' | 'road_network' | 'approximate_flight' | null
  departs_at: string | null; arrives_at: string | null; booking_url: string | null; link_type: 'booking' | 'search' | null
  road_route: Travel | null; evidence_ids: string[] }
export type Itinerary = { requirements: Requirements; days: ItineraryDay[]
  accommodation: Property | null; accommodation_alternatives: Property[]; attraction_alternatives: Attraction[]; intercity: Journey[]
  local_modes: string[]; budget: Budget; planning_rates?: PlanningRate[]
  evidence: Evidence[]; issues: { code: string; detail: string; blocking: boolean }[] }
export type LocalUsage = {
  local_public_transport_service?: 'bus' | 'metro' | null
  local_rides_per_traveller_per_day?: number | null
  local_vehicle_rides_per_day?: number | null
  local_vehicle_km_per_day?: number | null
  local_vehicle_packages_per_day?: number | null
  local_vehicle_count?: number
}

export type ItineraryResult = { status: 'generated' | 'budget_incomplete' | 'clarification_required' | 'generation_failed'
  version: number | null; itinerary: Itinerary | null; local_usage?: LocalUsage | null }

export type RefinementResult = { status: 'confirmation_required' | 'clarification_required' | 'modified' | 'budget_incomplete' | 'unchanged'
  result: ItineraryResult | null; detail: string | null }
export type VehicleCosts = Partial<Pick<NonNullable<Transport['vehicle']>, 'mileage_km_per_litre' | 'fuel_price_inr_per_litre' | 'tolls_inr' | 'parking_inr'>>

export type WorkspaceRefinement =
  | { kind: 'replace_attraction'; attraction_id: string; alternative_id: string }
  | { kind: 'replace_accommodation'; alternative_id: string }
  | { kind: 'pace'; pace: Pace }
  | { kind: 'local_transport'; modes: LocalMode[] }
  | { kind: 'local_usage'; usage: LocalUsage }
export type VersionSummary = { version: number; created_at: string }

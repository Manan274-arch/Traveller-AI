import type { Itinerary, RouteLeg } from '../contracts'
const hotel = { provider_id: 'hotel-1', name: 'Heritage Hotel', point: [75.81, 26.92] as [number, number], address: null }
const fort = { id: 'fort', name: 'Hawa Mahal', point: [75.8267, 26.9239] as [number, number],
  description: 'Visit Hawa Mahal in Jaipur.', visit_minutes: 60, duration_estimated: true, opens_minute: 540,
  closes_minute: 1020, evidence_ids: ['hours'] }
const hotelId = 'hotel:' + hotel.provider_id
export const networkLeg: RouteLeg = { origin_id: hotelId, destination_id: fort.id, attribution: 'OpenRouteService fixture',
  travel: { status: 'verified_network', profile: 'driving-car', distance_m: 2300, duration_s: 600,
    geometry: [hotel.point, [75.819, 26.925], fort.point] } }
export const matrixLeg: RouteLeg = { origin_id: fort.id, destination_id: hotelId, attribution: null,
  travel: { status: 'matrix_only', profile: 'driving-car', distance_m: 2500, duration_s: 720, geometry: null } }

export const fixture: Itinerary = {
  requirements: {
    destination: 'Jaipur, Rajasthan', origin: 'Delhi', duration_days: 2, travellers: 2,
    travel_dates: { precision: 'exact', start_date: '2027-02-10' }, budget: null, transport: null, accommodation: null,
    existing_bookings: [], preferences: { interests: [], pace: null, comfort: null, spending_priorities: [], notes: [] }, hard_constraints: [],
  },
  accommodation: hotel, attraction_alternatives: [{ ...fort, id: "jantar", name: "Jantar Mantar" }], accommodation_alternatives: [], intercity: [], local_modes: ['public_transport'],
  days: [
    { number: 1, date: '2027-02-10', theme: 'Pink City heritage', activities: [
      { kind: 'transfer', title: 'Travel and buffer', start_minute: 850, end_minute: 900, attraction: null },
      { kind: 'visit', title: fort.name, start_minute: 900, end_minute: 960, attraction: fort },
      { kind: 'transfer', title: 'Travel and buffer', start_minute: 960, end_minute: 990, attraction: null },
      { kind: 'meal', title: 'Meal break', start_minute: 990, end_minute: 1020, attraction: null },
    ], routes: [networkLeg, matrixLeg] },
    { number: 2, date: '2027-02-11', theme: 'Museum morning', activities: [
      { kind: 'visit', title: 'Albert Hall Museum', start_minute: 600, end_minute: 660, attraction: {
        ...fort, id: 'museum', name: 'Albert Hall Museum', point: [75.8195, 26.9117], description: null, evidence_ids: [],
      } },
    ], routes: [] },
  ],
  budget: { total: '25000', contingency_rate: '0.10', planned_spending: '22727.27', reserved_budget: '2272.73',
    allocations: { accommodation: '7954.54', intercity_transport: '6818.18', local_transport: '3409.09', food: '4545.46' },
    confirmed_total: '0', remaining_budget: '25000', known_low: '1200', known_high: '1600', estimated_high: null,
    complete: false, assessment: 'incomplete', expenses: [
      { component: 'accommodation', status: 'estimated', low: '1200', high: '1600', confirmed: '0',
        assumptions: ['Category-level stay estimate.'], evidence_ids: ['stay'] },
      { component: 'food', status: 'unknown', low: null, high: null, confirmed: '0', assumptions: [], evidence_ids: [] },
    ] },
  evidence: [{ id: 'hours', source_url: 'https://example.com/hours', attribution: 'Fixture', retrieved_at: '2026-12-15T12:00:00Z', claim: 'opening_hours' }],
  issues: [{ code: 'road_proxy', detail: 'Driving legs are road estimates.', blocking: false }],
}

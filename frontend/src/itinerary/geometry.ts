import type { Itinerary, ItineraryDay, Point, RouteLeg } from '../contracts'

export type MapPoint = [latitude: number, longitude: number]
export function toMapPoint(point?: Point | null): MapPoint | null {
  if (!point || point.length !== 2) return null
  const [lon, lat] = point
  // The backend stores GeoJSON-style longitude, latitude pairs.
  return Number.isFinite(lon) && Number.isFinite(lat) && Math.abs(lon) <= 180 && Math.abs(lat) <= 90
    ? [lat, lon] : null
}

export function dayMarkers(day: ItineraryDay, hotel: Itinerary['accommodation']) {
  const places = new Map<string, { id: string; name: string; point: MapPoint; number: number | null }>()
  let number = 0
  for (const activity of [...day.activities].sort((a, b) => a.start_minute - b.start_minute)) {
    if (activity.kind !== 'visit' || !activity.attraction) continue
    number++
    const { id, name, point } = activity.attraction
    const converted = toMapPoint(point)
    if (converted) places.set(id, { id, name, point: converted, number })
  }
  const point = toMapPoint(hotel?.point)
  if (hotel && point) {
    const id = 'hotel:' + hotel.provider_id
    places.set(id, { id, name: hotel.name, point, number: null })
  }
  return Array.from(places.values())
}

export function routeLine(leg: RouteLeg, points: ReadonlyMap<string, MapPoint>) {
  const { status, geometry } = leg.travel
  if (status === 'verified_network') {
    const positions = geometry?.map(toMapPoint)
    return positions && positions.length > 1 && positions.every(point => point !== null)
      ? { positions, approximate: false } : null
  }
  if (status !== 'matrix_only' && status !== 'straight_line_only') return null
  const start = points.get(leg.origin_id)
  const end = points.get(leg.destination_id)
  return start && end ? { positions: [start, end], approximate: true } : null
}

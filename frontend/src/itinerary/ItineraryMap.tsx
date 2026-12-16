import { useEffect, useMemo, useRef, useState } from 'react'
import { divIcon, type Marker as LeafletMarker } from 'leaflet'
import { MapContainer, Marker, Polyline, Popup, TileLayer, useMap } from 'react-leaflet'
import { MapPin } from 'lucide-react'
import 'leaflet/dist/leaflet.css'
import type { Itinerary, ItineraryDay } from '../contracts'
import { dayMarkers, routeLine, type MapPoint } from './geometry'

const tiles = import.meta.env.VITE_MAP_TILE_URL || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
const attribution = import.meta.env.VITE_MAP_ATTRIBUTION || '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>'

function Fit({ points }: { points: MapPoint[] }) {
  const map = useMap()
  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      map.invalidateSize()
      if (points.length) map.fitBounds(points, { padding: [32, 32], maxZoom: 16, animate: false })
    })
    const observer = new ResizeObserver(() => map.invalidateSize())
    observer.observe(map.getContainer())
    return () => { cancelAnimationFrame(frame); observer.disconnect() }
  }, [map, points])
  return null
}

function StopMarker({ marker, selected, select }: {
  marker: ReturnType<typeof dayMarkers>[number]; selected: boolean; select: (id: string) => void
}) {
  const item = useRef<LeafletMarker>(null)
  useEffect(() => { if (selected) item.current?.openPopup() }, [selected])
  const icon = divIcon({
    className: 'itinerary-marker' + (selected ? ' selected' : '') + (marker.number === null ? ' hotel' : ''),
    html: marker.number === null ? 'H' : String(marker.number),
    iconSize: [32, 32], iconAnchor: [16, 16], popupAnchor: [0, -16],
  })
  return <Marker ref={item} position={marker.point} icon={icon} title={marker.name} alt={marker.name}
    eventHandlers={{ click: () => select(marker.id) }}>
    <Popup><strong>{marker.name}</strong><br />{marker.number === null ? 'Accommodation' : 'Visit ' + marker.number}</Popup>
  </Marker>
}

export default function ItineraryMap({ day, hotel, selected, select }: {
  day: ItineraryDay; hotel: Itinerary['accommodation']; selected: string | null; select: (id: string) => void
}) {
  const [basemapUnavailable, setBasemapUnavailable] = useState(false)
  const { markers, lines, bounds } = useMemo(() => {
    const markers = dayMarkers(day, hotel)
    const endpoints = new Map(markers.map(marker => [marker.id, marker.point]))
    const lines = day.routes.flatMap((leg, index) => {
      const line = routeLine(leg, endpoints)
      return line ? [{ ...line, index }] : []
    })
    return { markers, lines, bounds: [...markers.map(marker => marker.point), ...lines.flatMap(line => line.positions)] }
  }, [day, hotel])
  return <section className="panel itinerary-map-panel" aria-label="Day map">
    <div className="panel-heading"><MapPin size={20} /><div><h2>Day {day.number} map</h2><p>Saved locations and route data for this day.</p></div></div>
    {bounds.length ? <MapContainer className="travel-map" center={bounds[0]} zoom={13} scrollWheelZoom={false}>
      <TileLayer url={tiles} attribution={attribution} maxNativeZoom={19}
        eventHandlers={{ tileerror: () => setBasemapUnavailable(true), load: event => {
          if (event.target.getContainer()?.querySelector('.leaflet-tile-loaded')) setBasemapUnavailable(false)
        } }} />
      <Fit points={bounds} />
      {lines.map(line => <Polyline key={line.index} positions={line.positions} pathOptions={{
        color: line.approximate ? '#8b602c' : '#245648', weight: line.approximate ? 3 : 4,
        dashArray: line.approximate ? '6 8' : undefined,
      }} />)}
      {markers.map(marker => <StopMarker key={marker.id} marker={marker} selected={selected === marker.id} select={select} />)}
    </MapContainer> : <p className="map-empty">There are no verified locations or drawable routes for this day.</p>}
    {bounds.length > 0 && <div className="map-legend" aria-label="Map legend">
      <span><i /> Network route</span><span><i className="approx" /> Approximate connection</span><span><b>H</b> Accommodation</span>
      {basemapUnavailable && <p role="status">Map background unavailable. Saved stops and routes are still shown.</p>}
      <p>Dashed connections do not represent navigable routes. Unavailable routes are omitted.</p>
      {[...new Set(day.routes.flatMap(leg => leg.attribution ? [leg.attribution] : []))].map(credit => <p key={credit}>{credit}</p>)}
    </div>}
  </section>
}

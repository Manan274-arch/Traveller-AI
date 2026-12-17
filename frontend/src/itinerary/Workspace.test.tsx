import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { Workspace } from './Workspace'
import { fixture, matrixLeg, networkLeg } from './fixture'
import { dayMarkers, routeLine, toMapPoint } from './geometry'
import type { ItineraryDay } from '../contracts'

vi.mock('./ItineraryMap', () => ({ default: ({ day, selected, select }: {
  day: ItineraryDay; selected: string | null; select: (id: string) => void
}) => <div aria-label="Mock map">{day.activities.flatMap(activity => activity.attraction ? [
  <button key={activity.attraction.id} type="button" aria-pressed={selected === activity.attraction.id}
    onClick={() => select(activity.attraction!.id)}>Map: {activity.attraction.name}</button>,
] : [])}</div> }))
afterEach(() => { cleanup(); vi.unstubAllGlobals() })
const show = () => render(<MemoryRouter initialEntries={['/trips/demo/itinerary']}><Routes>
  <Route path="/trips/:id/itinerary" element={<Workspace />} />
</Routes></MemoryRouter>)

it('loads saved itinerary, switches days, links evidence and synchronizes selection', async () => {
  const fetch = vi.fn(async () => new Response(JSON.stringify({ status: 'budget_incomplete', version: 4, itinerary: fixture })))
  vi.stubGlobal('fetch', fetch)
  show()
  expect(screen.getByRole('status').textContent).toContain('Loading')
  expect(await screen.findByRole('heading', { name: 'Jaipur, Rajasthan' })).toBeTruthy()
  expect(screen.getByText(/Version 4/)).toBeTruthy()
  expect(screen.getByText('Depart accommodation')).toBeTruthy()
  expect(screen.getByText('Return to accommodation')).toBeTruthy()
  expect(screen.getAllByText(/Road estimate/)).toHaveLength(2)
  expect(screen.getByText(/Driving routes represent roads, not public transport schedules/)).toBeTruthy()
  expect(screen.getByRole('alert').textContent).toContain('Some costs are unknown')
  const list = within(screen.getByRole('region', { name: 'Itinerary timeline' }))
  const visit = list.getByRole('button', { name: 'Hawa Mahal' })
  fireEvent.click(visit)
  expect(screen.getByRole('button', { name: 'Map: Hawa Mahal' }).getAttribute('aria-pressed')).toBe('true')
  fireEvent.click(screen.getByRole('button', { name: /Day 2/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Map: Albert Hall Museum' }))
  expect(list.getByRole('button', { name: 'Albert Hall Museum' }).getAttribute('aria-pressed')).toBe('true')
  expect(screen.queryByRole('button', { name: 'Hawa Mahal' })).toBeNull()
  fireEvent.click(screen.getByText('Itinerary sources (1)'))
  expect(screen.getByRole('link', { name: 'example.com' }).getAttribute('href')).toBe('https://example.com/hours')
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch).toHaveBeenCalledWith('/api/v1/trips/demo/itineraries', expect.objectContaining({ method: 'GET' }))
})

it('supports unavailable and empty itinerary states', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'Backend unavailable' }), { status: 503 }))
    .mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'Itinerary not found' }), { status: 404 }))
  vi.stubGlobal('fetch', fetch)
  show()
  expect(await screen.findByRole('alert')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  expect(await screen.findByRole('heading', { name: 'No saved itinerary' })).toBeTruthy()
})

it('converts coordinates, draws verified geometry and distinguishes both approximate statuses', () => {
  const markers = dayMarkers(fixture.days[0], fixture.accommodation)
  const endpoints = new Map(markers.map(marker => [marker.id, marker.point]))
  expect(markers.find(item => item.number === 1)?.point).toEqual([26.9239, 75.8267])
  expect(toMapPoint([181, 26])).toBeNull()
  expect(toMapPoint(null)).toBeNull()
  expect(routeLine(networkLeg, endpoints)).toEqual({ approximate: false, positions: [
    [26.92, 75.81], [26.925, 75.819], [26.9239, 75.8267],
  ] })
  expect(routeLine(matrixLeg, endpoints)?.approximate).toBe(true)
  expect(routeLine({ ...matrixLeg, travel: { ...matrixLeg.travel, status: 'straight_line_only' } }, endpoints)?.approximate).toBe(true)
  expect(routeLine({ ...networkLeg, travel: { ...networkLeg.travel, geometry: [[181, 26], [75, 26]] } }, endpoints)).toBeNull()
  expect(routeLine({ ...matrixLeg, travel: { ...matrixLeg.travel, status: 'unresolved' } }, endpoints)).toBeNull()
  expect(routeLine(matrixLeg, new Map())).toBeNull()
  expect(dayMarkers({ ...fixture.days[1], activities: [] }, null)).toEqual([])
})

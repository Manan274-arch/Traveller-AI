import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { Workspace } from './Workspace'
import { fixture } from './fixture'

vi.mock('./ItineraryMap', () => ({ default: () => null }))
const response = (value: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(value), { status }))
const saved = (version: number, itinerary = fixture) => ({ version, itinerary, status: 'budget_incomplete' })
function open(query = '') {
  render(<MemoryRouter initialEntries={['/trips/demo/itinerary' + query]}><Routes>
    <Route path="/trips/:id/itinerary" element={<Workspace />} />
  </Routes></MemoryRouter>)
}
function expand(label: string) {
  if (label === 'Trip assistant' || label === 'Trip history') {
    fireEvent.click(screen.getByRole('button', { name: label }))
    return
  }
  const details = screen.getByText(label, { selector: 'summary' }).parentElement!
  details.setAttribute('open', '')
  fireEvent(details, new Event('toggle'))
}
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('loads stored messages, preserves a draft on failure and distinguishes answers, clarification and requirements review', async () => {
  const replies = [
    ['answered', 'Some expenses remain unknown.'],
    ['clarification_required', 'Which day should change?'],
    ['confirmation_required', 'Review the updated requirements.'],
  ]
  let fail = true
  const fetch = vi.fn((url: string, init: RequestInit) => {
    if (url.endsWith('/itineraries')) return response(saved(1))
    if (init.method === 'GET') return response([{ id: 'old', role: 'assistant', text: 'Earlier conversation.' }])
    if (fail) { fail = false; return response({}, 503) }
    const [status, reply] = replies.shift()!
    return response({ status, reply, rejected: [], itinerary_version: null })
  })
  vi.stubGlobal('fetch', fetch)
  open('?section=budget')
  await screen.findByText(/Version 1/)
  expect(fetch).toHaveBeenCalledTimes(1)
  expand('Trip assistant')
  await screen.findByText('Earlier conversation.')
  const input = screen.getByRole<HTMLTextAreaElement>('textbox')
  const send = () => fireEvent.click(screen.getByRole('button', { name: 'Send message' }))
  fireEvent.change(input, { target: { value: 'How much remains?' } })
  send()
  fireEvent.submit(input.form!)
  await waitFor(() => expect(screen.getByRole('button', { name: 'Send message' })).toHaveProperty('disabled', false))
  expect(input.value).toBe('How much remains?')
  expect(fetch.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(1)
  send()
  await screen.findByText('Some expenses remain unknown.')
  fireEvent.change(input, { target: { value: 'Change a visit.' } })
  send()
  await screen.findByText('Which day should change?')
  expect(screen.getByText('Please clarify before a change can be saved.')).toBeTruthy()
  fireEvent.change(input, { target: { value: 'Change the destination.' } })
  send()
  await screen.findByRole('link', { name: 'Review trip details' })
  expect(screen.getByText(/Version 1/)).toBeTruthy()
})

it('uses backend attraction IDs and shows the saved replacement on the selected day', async () => {
  const alternative = fixture.attraction_alternatives[0]
  const days = fixture.days.map(day => day.number === 2 ? {
    ...day, activities: day.activities.map(activity => ({ ...activity, title: alternative.name, attraction: alternative })),
  } : day)
  const fetch = vi.fn((_url: string, init: RequestInit) => init.method === 'GET' ? response(saved(1)) :
    response({ status: 'modified', result: saved(2, { ...fixture, days, attraction_alternatives: [] }) }))
  vi.stubGlobal('fetch', fetch)
  open()
  fireEvent.click(await screen.findByRole('button', { name: /Day 2/ }))
  expand('Replace attraction')
  fireEvent.change(screen.getByLabelText(/Choose an alternative/), { target: { value: alternative.id } })
  fireEvent.click(screen.getByRole('button', { name: 'Replace this visit' }))
  await screen.findByRole('button', { name: alternative.name })
  expect(screen.getByRole('button', { name: /Day 2/ }).getAttribute('aria-pressed')).toBe('true')
  expect(JSON.parse(String(fetch.mock.calls[1][1].body))).toEqual({
    kind: 'replace_attraction', expected_version: 1, alternative_id: alternative.id, attraction_id: 'museum',
  })
})

it('opens a read-only snapshot and restores it as a new current version', async () => {
  let current = 2
  const fetch = vi.fn((url: string, init: RequestInit) => {
    if (init.method === 'POST' && url.endsWith('/restore')) { current = 3; return response(saved(current)) }
    if (url.includes('/history?')) return response(Array.from({ length: current }, (_, i) =>
      ({ version: current - i, created_at: '2026-12-15T12:00:00Z' })))
    return response(saved(url.endsWith('/1') ? 1 : current))
  })
  vi.stubGlobal('fetch', fetch)
  open('?section=budget&version=1')
  await screen.findByText(/historical version 1/)
  expect(screen.queryByRole('button', { name: 'Trip assistant' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Add expense' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Budget settings' })).toBeNull()
  expand('Trip history')
  fireEvent.click(await screen.findByRole('button', { name: 'Restore version 1' }))
  expect(fetch.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(0)
  fireEvent.click(screen.getByRole('button', { name: 'Confirm restoration' }))
  await screen.findByText(/restored as version 3/)
  expect(screen.getByRole('heading', { name: 'Trip budget' })).toBeTruthy()
  expect(JSON.parse(String(fetch.mock.calls.find(([, init]) => init.method === 'POST')![1].body)))
    .toEqual({ expected_version: 2, version: 1 })
})



it('keeps the original stay after an expired option and applies a confirmed replacement to the shared snapshot', async () => {
  const property = { provider_id: 'garden', name: 'Garden Inn', point: null, address: null }
  const plan = { ...fixture, accommodation_alternatives: [property] }
  let expired = true
  const fetch = vi.fn((url: string, init: RequestInit) => {
    if (init.method === 'GET') return response(saved(1, plan))
    expect(url).toMatch(/\/refinement$/)
    if (expired) { expired = false; return response({ code: 'trip_state_conflict', detail: 'Select a verified accommodation candidate.' }, 409) }
    return response({ status: 'modified', result: saved(2, { ...plan, accommodation: property }) })
  })
  vi.stubGlobal('fetch', fetch)
  open('?section=accommodation')
  fireEvent.click(await screen.findByRole('button', { name: 'Review this stay' }))
  expect(screen.getByRole('dialog', { name: 'Switch to Garden Inn?' })).toBeTruthy()
  expect(fetch.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(0)
  const confirm = () => fireEvent.click(screen.getByRole('button', { name: 'Confirm stay change' }))
  confirm()
  await screen.findByText('This stay is no longer available as an option. Find more stays and try again.')
  expect(screen.getByRole('heading', { name: 'Heritage Hotel' })).toBeTruthy()
  confirm()
  await screen.findByText(/Version 2/)
  expect(screen.queryByRole('heading', { name: 'Heritage Hotel' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Budget' }))
  expect(screen.getByText(/Version 2/)).toBeTruthy()
  expect(JSON.parse(String(fetch.mock.calls.at(-1)![1].body))).toEqual({
    kind: 'replace_accommodation', alternative_id: 'garden', expected_version: 1,
  })
})

it('refreshes the persisted version after a successful assistant change across workspace sections', async () => {
  const changed = { ...fixture, accommodation: { ...fixture.accommodation!, name: 'Garden Inn' } }
  const fetch = vi.fn((url: string, init: RequestInit) => {
    if (init.method === 'POST') return response({ status: 'modified', reply: 'Your stay was updated.', rejected: [], itinerary_version: 2 })
    if (url.includes('/messages?')) return response([])
    return url.endsWith('/2') ? response(saved(2, changed)) : response(saved(1))
  })
  vi.stubGlobal('fetch', fetch)
  open('?section=budget')
  await screen.findByText(/Version 1/)
  expand('Trip assistant')
  await screen.findByText('No messages yet.')
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Switch my stay to Garden Inn.' } })
  fireEvent.click(screen.getByRole('button', { name: 'Send message' }))
  await screen.findByText('Your stay was updated.')
  expect(screen.getByText(/Version 2/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Accommodation' }))
  expect(screen.getByRole('heading', { name: 'Garden Inn' })).toBeTruthy()
  expect(fetch.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(1)
})

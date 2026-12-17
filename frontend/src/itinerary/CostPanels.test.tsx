import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { Workspace } from './Workspace'
import { fixture } from './fixture'
import type { Itinerary } from '../contracts'

const path = '/api/v1/trips/demo'
const answer = (value: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(value), { status }))
const snapshot = (plan: Itinerary = fixture, version = 1) => ({ version, itinerary: plan, status: plan.budget.complete ? 'generated' : 'budget_incomplete' })
const app = (section: string) => render(<MemoryRouter initialEntries={['/trips/demo/itinerary?section=' + section]}><Routes>
  <Route path="/trips/:id/itinerary" element={<Workspace />} />
</Routes></MemoryRouter>)
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers() })

it('shows unknown costs and uses updated versions for a partial expense and contingency', async () => {
  let version = 1
  type Write = { url: string; body: Record<string, unknown> }
  const writes: Write[] = []
  const fetch = vi.fn((url: string, init: RequestInit) => {
    if (init.method === 'GET') return answer(snapshot())
    writes.push({ url, body: JSON.parse(String(init.body)) })
    version++
    return answer({ status: 'budget_incomplete', result: snapshot({
      ...fixture, budget: { ...fixture.budget, confirmed_total: '300', remaining_budget: '24700', expenses: [
        ...fixture.budget.expenses.slice(0, 1),
        { component: 'food', status: 'partial', low: null, high: null, confirmed: '300', evidence_ids: [], assumptions: [] },
      ] },
    }, version) })
  })
  vi.stubGlobal('fetch', fetch)
  app('budget')
  expect(await screen.findByRole('heading', { name: 'Trip budget' })).toBeTruthy()
  expect(screen.getByText('Costs incomplete')).toBeTruthy()
  expect(screen.getAllByText('No estimate available yet.').length).toBeGreaterThan(0)
  fireEvent.click(screen.getByRole('button', { name: 'Add expense' }))
  fireEvent.change(screen.getByLabelText(/Amount paid/), { target: { value: '300' } })
  fireEvent.change(screen.getByLabelText(/Does this cover/), { target: { value: 'partial' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save expense' }))
  expect(await screen.findByText(/Version 2/)).toBeTruthy()
  expect(screen.getByText(/The rest is unknown/)).toBeTruthy()
  expect(writes[0]).toMatchObject({ url: path + '/expenses', body: { expected_version: 1, expenses: [
    { category: 'food', component: 'food', amount: '300', coverage: 'partial' },
  ] } })
  fireEvent.click(screen.getByRole('button', { name: 'Close Record an expense' }))
  fireEvent.click(screen.getByRole('button', { name: 'Budget settings' }))
  fireEvent.click(screen.getByText('Change contingency'))
  fireEvent.change(screen.getByLabelText(/How much should we set aside|How much should be set aside/), { target: { value: '15' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save contingency' }))
  expect(await screen.findByText(/Version 3/)).toBeTruthy()
  expect(writes[1]).toMatchObject({ url: path + '/allocations', body: { expected_version: 2, allocations: null, reserve_rate: '0.1500' } })
  fireEvent.click(screen.getByRole('button', { name: 'Transport' }))
  expect(await screen.findByRole('heading', { name: 'Journey there' })).toBeTruthy()
  expect(screen.getByText(/Version 3/)).toBeTruthy()
})

it('submits exact allocation strings and handles a version conflict without retrying the mutation', async () => {
  const fetch = vi.fn((_: string, init: RequestInit) => init.method === 'GET'
    ? answer(snapshot({ ...fixture, budget: { ...fixture.budget, complete: true, assessment: 'within_budget' } }))
    : answer({ code: 'stale_version', detail: 'Internal conflict detail' }, 409))
  vi.stubGlobal('fetch', fetch)
  app('budget')
  expect(await screen.findByText('Estimated within budget')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Budget settings' }))
  fireEvent.click(screen.getByText('Adjust spending allocations'))
  fireEvent.click(screen.getByRole('button', { name: 'Save allocations' }))
  expect(await screen.findByText('This itinerary has a newer version. Load it before making changes.')).toBeTruthy()
  expect(screen.queryByText('Internal conflict detail')).toBeNull()
  const writes = fetch.mock.calls.filter(([, init]) => init.method === 'PATCH')
  expect(writes).toHaveLength(1)
  expect(JSON.parse(String(writes[0][1].body)).allocations).toEqual(fixture.budget.allocations)
  fireEvent.click(screen.getByRole('button', { name: 'Load latest version' }))
  await waitFor(() => expect(fetch.mock.calls.filter(([, init]) => init.method === 'GET')).toHaveLength(2))
})

it('separates category costs from property pricing and only discovers on request', async () => {
  let complete: (response: Response) => void = () => undefined
  const fetch = vi.fn((_: string, init: RequestInit) => init.method === 'GET'
    ? answer(snapshot()) : new Promise<Response>(resolve => { complete = resolve }))
  vi.stubGlobal('fetch', fetch)
  app('accommodation')
  expect(await screen.findByRole('heading', { name: 'Heritage Hotel' })).toBeTruthy()
  expect(screen.getByText(/not a quote for a specific property/)).toBeTruthy()
  expect(screen.getByRole('link', { name: /Browse hotels on Maps/ })).toBeTruthy()
  expect(fetch).toHaveBeenCalledTimes(1)
  vi.useFakeTimers()
  fireEvent.click(screen.getByRole('button', { name: 'Find more stays' }))
  expect(screen.getByRole('button', { name: 'Looking for stays…' })).toBeTruthy()
  await act(async () => {
    complete(new Response(JSON.stringify({ gaps: [], candidates: [{ provider_id: 'new', name: 'Garden Inn', address: null, point: null }] })))
  })
  expect(screen.getByRole('heading', { name: 'Garden Inn' })).toBeTruthy()
  expect(screen.getByText(/expire after 30 minutes/)).toBeTruthy()
  expect(screen.getByRole('heading', { name: 'Heritage Hotel' })).toBeTruthy()
  act(() => { vi.advanceTimersByTime(30 * 60 * 1000) })
  expect(screen.getByText(/additional results expired/)).toBeTruthy()
  expect(screen.queryByRole('heading', { name: 'Garden Inn' })).toBeNull()
})

it('shows outward and return journeys and sends only supported driving cost inputs', async () => {
  const plan: Itinerary = {
    ...fixture,
    requirements: { ...fixture.requirements, transport: { return_required: true, intercity: null, local_modes: [], vehicle: {
      use_locally: true, fuel_type: 'petrol', mileage_km_per_litre: '15', fuel_price_inr_per_litre: '100', tolls_inr: null, parking_inr: null,
    } } },
    intercity: [{ direction: 'outbound', mode: 'own_car', estimated_minutes: null, departs_at: null, arrives_at: null,
      booking_url: null, link_type: null, evidence_ids: [], road_route: {
        status: 'verified_network', profile: 'driving-car', distance_m: 180000, duration_s: 10000, geometry: null,
      } }],
  }
  const fetch = vi.fn((_: string, init: RequestInit) => init.method === 'GET' ? answer(snapshot(plan))
    : answer({ status: 'budget_incomplete', result: snapshot(plan, 2) }))
  vi.stubGlobal('fetch', fetch)
  app('transport')
  await screen.findByRole('heading', { name: 'Journey back' })
  expect(screen.getByText(/Indicative fuel use 12.0 L/)).toBeTruthy()
  const section = within(screen.getByRole('region', { name: 'Transportation' }))
  expect(section.getAllByText(/Journey time not available/)).toHaveLength(2)
  fireEvent.change(section.getByLabelText(/Fuel price/), { target: { value: '104' } })
  fireEvent.click(section.getByRole('button', { name: 'Save driving costs' }))
  await screen.findByText(/Version 2/)
  const [, options] = fetch.mock.calls.find(([, options]) => options.method === 'POST')!
  expect(JSON.parse(String(options.body))).toEqual({ kind: 'vehicle', expected_version: 1, vehicle: {
    mileage_km_per_litre: '15', fuel_price_inr_per_litre: '104', tolls_inr: null, parking_inr: null,
  } })
})

it('labels AI and mixed estimates with indicative affordability', async () => {
  const plan: Itinerary = { ...fixture, budget: {
    ...fixture.budget, complete: true, assessment: 'within_budget', assessment_basis: 'indicative_ai',
    contains_ai_estimates: true, expenses: [
      { component: 'food', status: 'estimated', provenance: 'ai_estimate', low: '300', high: '500',
        confirmed: '0', evidence_ids: [], assumptions: [] },
      { component: 'outbound_intercity', status: 'estimated', provenance: 'mixed', low: '900', high: '1200',
        confirmed: '0', evidence_ids: ['toll-evidence'], assumptions: [], planning_rates: [{
          component: 'outbound_intercity', unit: 'per_litre', low: '95', high: '105',
          currency: 'INR', fuel_type: 'petrol', assumption: 'Indicative unit rate',
        }] },
    ],
  } }
  vi.stubGlobal('fetch', vi.fn(() => answer(snapshot(plan))))
  app('budget')
  expect(await screen.findByText('AI planning estimate')).toBeTruthy()
  expect(screen.getAllByText(/Actual prices may differ/)).toHaveLength(1)
  expect(screen.getByText('Mixed estimate')).toBeTruthy()
  expect(screen.queryByText(/Unverified planning range/)).toBeNull()
  expect(screen.getByText('Indicatively within budget')).toBeTruthy()
})

it('provides external hotel searches even when map discovery returns no stays', async () => {
  const plan: Itinerary = { ...fixture, accommodation: null, accommodation_alternatives: [] }
  const fetch = vi.fn(() => answer(snapshot(plan)))
  vi.stubGlobal('fetch', fetch)
  app('accommodation')
  expect(await screen.findByRole('heading', { name: 'No mapped stays found yet' })).toBeTruthy()
  expect(screen.getByRole('link', { name: /Browse hotels on Maps/ }).getAttribute('href')).toContain('google.com/maps/search/')
  expect(screen.getByRole('link', { name: /Search booking options/ }).getAttribute('href')).toContain('google.com/search?')
  expect(fetch).toHaveBeenCalledTimes(1)
})

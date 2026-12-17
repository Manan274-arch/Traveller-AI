import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { App } from './App'
import type { Requirements, Trip } from './contracts'
import { journeyReviewErrors, requirementsPatch } from './RequirementsEditor'

const tripId = 'trip-1'
const path = '/api/v1/trips/' + tripId
const requirements: Requirements = {
  destination: 'Jaipur', origin: null, duration_days: null, travellers: null, budget: null, travel_dates: null,
  transport: null, accommodation: null, existing_bookings: null,
  preferences: { interests: ['Architecture'], pace: null, comfort: null, spending_priorities: [], notes: [] },
  hard_constraints: [],
}
const ready: Requirements = {
  ...requirements, origin: 'Delhi', duration_days: 4, travellers: 2, budget: { amount: '25000', currency: 'INR', reserve_rate: null },
  travel_dates: { precision: 'exact', start_date: '2027-02-10' }, transport: { return_required: true, intercity: { outbound: { mode: 'train', strength: 'preferred' }, return: null }, local_modes: null, vehicle: null },
  existing_bookings: [],
}
const draft = (req = requirements): Trip => ({ id: tripId, created_at: '', updated_at: '', status: 'draft', requirements: req })
const confirmed = (): Trip => ({ ...draft(ready), status: 'confirmed', requirements: ready })
const turn = { status: 'clarification_required', reply: 'When would you like to travel?', missing: ['travel_dates'], rejected: [], saved: ['origin'],
  trip: draft({ ...requirements, origin: 'Delhi' }) }
const completion = { version: 1, status: 'budget_incomplete', itinerary: { requirements: ready, accommodation: null, days: [], local_modes: [], budget: { expenses: [] }, evidence: [], issues: [] } }
const fetchMock = vi.fn<(url: string, init: RequestInit) => Promise<Response>>()
const answer = (data: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(data), { status }))
const requestCount = (method: string, url: string) => fetchMock.mock.calls.filter(([input, init]) => input === url && init.method === method).length
const show = (route: string) => render(<MemoryRouter initialEntries={[route]}><App /></MemoryRouter>)
let streams: FakeStream[]

class FakeStream extends EventTarget {
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  close = vi.fn()
  constructor(readonly path: string, readonly options: EventSourceInit) { super(); streams.push(this) }
  emit(event: string, body: unknown, id = '') {
    this.dispatchEvent(new MessageEvent(event, { data: JSON.stringify(body), lastEventId: id }))
  }
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  streams = []
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
  vi.stubGlobal('EventSource', FakeStream)
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('landing and discovery', () => {
  it('shows backend trips and posts the editable initial prompt once with cookies and CSRF', async () => {
    fetchMock.mockImplementation((url, options) => {
      if (url.includes('limit=12')) return answer({ items: [draft()], total: 1, offset: 0, limit: 12 })
      if (url === '/api/v1/trips' && options.method === 'POST') return answer(draft(), 201)
      if (url === path + '/messages') return answer(turn)
      if (url.includes('/messages?')) return answer([{ id: 'm1', role: 'assistant', text: turn.reply, interaction: { missing: ['travel_dates'] } }])
      if (url.endsWith('/itineraries')) return answer({ detail: 'Itinerary not found.' }, 404)
      return answer(turn.trip)
    })
    show('/')
    expect(screen.getByRole('heading', {name: 'Your next adventure starts here.'})).toBeTruthy()
    expect(await screen.findByRole('link', { name: /Jaipur.*Resume planning/ })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'New trip' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Start conversation' }))
    fireEvent.click(screen.getByRole('button', { name: 'Jaipur by train' }))
    const input = screen.getByRole('textbox', { name: /What kind of trip/ })
    expect((input as HTMLTextAreaElement).value).toContain('₹25,000')
    fireEvent.change(input, { target: { value: 'Four days from Delhi, please.' } })
    const submit = screen.getByRole('button', { name: 'Send trip idea' })
    fireEvent.click(submit)
    fireEvent.click(submit)
    expect(await screen.findByText(turn.reply)).toBeTruthy()
    expect(screen.getByText('Delhi')).toBeTruthy()
    expect(requestCount('POST', path + '/messages')).toBe(1)
    expect(requestCount('POST', '/api/v1/trips')).toBe(1)
    const [, init] = fetchMock.mock.calls.find(([url]) => url === path + '/messages')!
    expect(init.credentials).toBe('include')
    expect(init.headers).toMatchObject({ 'X-Traveller-CSRF': '1' })
    expect(JSON.parse(String(init.body))).toEqual({ text: 'Four days from Delhi, please.' })
  })

  it('preserves unsent input after a network failure and does not permit premature generation', async () => {
    fetchMock.mockImplementation((url, init) => {
      if (url.includes('/messages?')) return answer([])
      if (url.endsWith('/itineraries')) return answer({}, 404)
      if (init.method === 'POST') return Promise.reject(new Error('offline'))
      return answer(draft())
    })
    show('/trips/' + tripId)
    await screen.findByText(/Tell us where you’re starting/)
    const input = screen.getByRole('textbox', { name: 'Message Traveller AI' }) as HTMLTextAreaElement
    fireEvent.change(input, { target: { value: 'My draft message' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send message' }))
    expect((await screen.findByRole('alert')).textContent).toContain('Could not reach Traveller AI')
    expect(input.value).toBe('My draft message')
    fireEvent.click(screen.getByRole('button', { name: 'Review my trip' }))
    expect((screen.getByRole('button', { name: 'Confirm my trip' }) as HTMLButtonElement).disabled).toBe(true)
    expect(screen.queryByRole('button', { name: 'Generate itinerary' })).toBeNull()
  })

  it('sends a narrow structured patch and shows backend validation', async () => {
    fetchMock.mockImplementation((url, init) => {
      if (url.includes('/messages?')) return answer([])
      if (url.endsWith('/itineraries')) return answer({}, 404)
      if (init.method === 'PATCH') return answer({ detail: [{ loc: ['body', 'requirements', 'origin'], msg: 'Pick a city.' }] }, 422)
      return answer(draft(ready))
    })
    show('/trips/' + tripId)
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Where are you leaving from?' }), { target: { value: 'Agra' } })
    fireEvent.click(screen.getByRole('button', { name: 'Review my trip' }))
    await screen.findByText('Pick a city.')
    expect((await screen.findByRole('alert')).textContent).toContain('Check the highlighted details')
    const [, init] = fetchMock.mock.calls.find(([, options]) => options.method === 'PATCH')!
    expect(JSON.parse(String(init.body))).toEqual({ requirements: { origin: 'Agra' } })
    expect(ready.preferences.interests).toEqual(['Architecture'])
  })
})

describe('generation', () => {
  it('confirms explicitly, starts once, and shows persisted completion through SSE', async () => {
    let finished = false
    fetchMock.mockImplementation((url, init) => {
      if (url.includes('/messages?')) return answer([])
      if (url.endsWith('/confirm')) return answer(confirmed())
      if (url.endsWith('/runs/generation')) return answer({id: 'r1', status: 'queued', stages: [], outcome: null}, 202)
      if (url.endsWith('/runs/r1')) return answer({id: 'r1', status: 'running', stages: [], outcome: null})
      if (url.includes('/itineraries')) return finished ? answer(completion) : answer({}, 404)
      return answer(init.method === 'GET' ? draft(ready) : confirmed())
    })
    show('/trips/' + tripId)
    fireEvent.click(await screen.findByRole('button', { name: 'Review my trip' }))
    expect(requestCount('POST', path + '/confirm')).toBe(0)
    fireEvent.click(screen.getByRole('button', { name: 'Confirm my trip' }))
    const generate = await screen.findByRole('button', { name: 'Generate itinerary' })
    fireEvent.click(generate); fireEvent.click(generate)
    await waitFor(() => expect(streams.length).toBe(1))
    expect(streams[0].options.withCredentials).toBe(true)
    act(() => streams[0].emit('stage', { stage: 'research' }, '1'))
    expect(screen.getByText('Researching your destination')).toBeTruthy()
    finished = true
    act(() => streams[0].emit('completed', { status: 'budget_incomplete', version: 1 }, '2'))
    expect(await screen.findByText('This itinerary has no saved days to display.')).toBeTruthy()
    expect(screen.getByText(/Version 1/)).toBeTruthy()
    expect(requestCount('POST', path + '/runs/generation')).toBe(1)
    expect(streams[0].close).toHaveBeenCalled()
  })

  it('recovers a stored run after refresh, reconnects on interruption and displays quota exhaustion', async () => {
    localStorage.setItem('traveller-active-run:' + tripId, 'r1')
    let terminal = false
    fetchMock.mockImplementation(url => {
      if (url.includes('/messages?')) return answer([])
      if (url.includes('/itineraries')) return answer({}, 404)
      if (url.endsWith('/runs/r1')) return answer(terminal
        ? { id: 'r1', status: 'failed', stages: [], outcome: { status: 'generation_failed', issues: [{ code: 'run_quota_exhausted', detail: 'Daily generation quota exhausted.' }] } }
        : { id: 'r1', status: 'running', stages: ['location_verification'], outcome: null })
      return answer(confirmed())
    })
    show('/trips/' + tripId)
    expect(await screen.findByText('Verifying locations')).toBeTruthy()
    await waitFor(() => expect(streams.length).toBe(1))
    terminal = true
    act(() => streams[0].onerror?.())
    expect(within(await screen.findByRole('alert')).getByText('Daily generation quota exhausted.')).toBeTruthy()
    expect(requestCount('GET', path + '/runs/r1')).toBe(2)
    expect(requestCount('POST', path + '/runs/generation')).toBe(0)
  })
})

it('keeps unchanged requirements and sends all fields of a changed date variant', () => {
  expect(requirementsPatch(ready, { ...ready, travel_dates: { precision: 'month', year: 2027, month: 3 } }))
    .toEqual({ travel_dates: { precision: 'month', year: 2027, month: 3 } })
})

it('chooses the existing location candidate, confirms, and automatically starts one successor run', async () => {
  localStorage.setItem('traveller-active-run:' + tripId, 'r1')
  fetchMock.mockImplementation((url, init) => {
    if (url.includes('/messages?')) return answer([])
    if (url.endsWith('/itineraries')) return answer({}, 404)
    if (url.endsWith('/runs/r1')) return answer({ id: 'r1', status: 'completed', stages: ['location_verification'],
      outcome: { status: 'clarification_required', destination_resolution: { status: 'ambiguous', candidates: [
        { city: 'Jaipur', region: 'Rajasthan', county: 'Jaipur' },
        { city: 'Jaipur', region: 'Odisha', county: null },
      ] } } })
    if (init.method === 'POST' && url.endsWith('/destination')) return answer(draft({ ...ready, destination: 'Jaipur, Rajasthan' }))
    if (init.method === 'POST' && url.endsWith('/confirm')) return answer({ ...confirmed(), requirements: { ...ready, destination: 'Jaipur, Rajasthan' } })
    if (url.endsWith('/runs/generation')) return answer({ id: 'r2', status: 'queued', stages: [], outcome: null }, 202)
    if (url.endsWith('/runs/r2')) return answer({ id: 'r2', status: 'running', stages: ['research'], outcome: null })
    return answer(confirmed())
  })
  show('/trips/' + tripId)
  const candidate = await screen.findByRole('button', { name: /Jaipur, Rajasthan/ })
  await waitFor(() => expect((candidate as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(candidate); fireEvent.click(candidate)
  expect(await screen.findByRole('heading', { name: 'Jaipur, Rajasthan' })).toBeTruthy()
  await screen.findByText('Researching your destination')
  const [, init] = fetchMock.mock.calls.find(([url]) => url.endsWith('/destination'))!
  expect(JSON.parse(String(init.body))).toEqual({ candidate_index: 0 })
  expect(requestCount('POST', path + '/runs/generation')).toBe(1)
  expect(requestCount('POST', path + '/confirm')).toBe(1)
  expect(requestCount('POST', path + '/runs/r1/destination')).toBe(1)
  expect(localStorage.getItem('traveller-active-run:' + tripId)).toBe('r2')
})

describe('guided discovery', () => {
  it('starts without a prompt, validates inline, adapts to the transport selection, and confirms through the shared API', async () => {
    let current = draft()
    fetchMock.mockImplementation((url, init) => {
      if (url.includes('limit=12')) return answer({ items: [], limit: 12, offset: 0, total: 0 })
      if (url.includes('/messages?')) return answer([])
      if (url.endsWith('/itineraries')) return answer({}, 404)
      if (url === '/api/v1/trips' && init.method === 'POST') return answer(current, 201)
      if (init.method === 'PATCH') {
        const changes = JSON.parse(String(init.body)).requirements
        current = draft({ ...requirements, ...changes })
        return answer(current)
      }
      if (url.endsWith('/confirm')) return answer({ ...current, status: 'confirmed' })
      return answer(current)
    })
    show('/')
    await screen.findByText('No trips yet')
    fireEvent.click(screen.getByRole('button', { name: 'Start planning' }))
    fireEvent.change(screen.getByRole('textbox', { name: 'Destination' }), { target: { value: 'Jaipur' } })
    fireEvent.click(screen.getByRole('button', { name: 'Open questionnaire' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Review my trip' }))
    expect(screen.getByText('Enter the city you will leave from.')).toBeTruthy()
    expect(requestCount('PATCH', path)).toBe(0)
    fireEvent.change(screen.getByRole('textbox', { name: 'Where are you leaving from?' }), { target: { value: 'Delhi' } })
    fireEvent.change(screen.getByRole('spinbutton', { name: 'How many days is the trip?' }), { target: { value: '4' } })
    fireEvent.change(screen.getByRole('spinbutton', { name: 'How many people are travelling?' }), { target: { value: '2' } })
    fireEvent.change(screen.getByRole('combobox', { name: 'When would you like to travel?' }), { target: { value: 'exact' } })
    fireEvent.change(screen.getByLabelText(/First day of your trip/), { target: { value: '2027-02-10' } })
    const localCar = () => screen.getByRole('checkbox', { name: 'My own car' }) as HTMLInputElement
    fireEvent.click(screen.getByRole('button', { name: 'My own car' }))
    expect(localCar().checked).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'Train' }))
    expect(localCar().checked).toBe(false)
    expect(screen.queryByText('Fuel and driving costs')).toBeNull()
    fireEvent.change(screen.getByRole('combobox', { name: 'Will you need a return journey?' }), { target: { value: 'yes' } })
    const returnSelect = screen.getByRole('combobox', { name: 'How would you like to get back?' })
    expect(within(returnSelect).getByRole('option', { name: 'Same as outbound (Train)' })).toBeTruthy()
    expect(within(returnSelect).queryByRole('option', { name: 'Train' })).toBeNull()
    fireEvent.click(screen.getByText('Arrival and departure day timing'))
    fireEvent.change(screen.getByLabelText('When can you start exploring on arrival day?'), { target: { value: '10:30' } })
    fireEvent.change(screen.getByLabelText('Until what time can you explore on your last day?'), { target: { value: '16:00' } })
    fireEvent.change(screen.getByRole('spinbutton', { name: /group budget/ }), { target: { value: '25000' } })
    fireEvent.change(screen.getByRole('combobox', { name: 'Have you booked anything already?' }), { target: { value: 'no' } })
    fireEvent.click(screen.getByRole('button', { name: 'Review my trip' }))
    expect(await screen.findByRole('heading', { name: 'Review your trip' })).toBeTruthy()
    expect(screen.getByText('10:30')).toBeTruthy()
    expect(screen.getByText('16:00')).toBeTruthy()
    expect(screen.getByText(/Trip details saved/)).toBeTruthy()
    expect(requestCount('POST', path + '/confirm')).toBe(0)
    fireEvent.click(screen.getByRole('button', { name: 'Confirm my trip' }))
    expect(await screen.findByRole('button', { name: 'Generate itinerary' })).toBeTruthy()
    expect(requestCount('PATCH', path)).toBe(1)
    expect(requestCount('POST', path + '/confirm')).toBe(1)
    expect(requestCount('POST', path + '/messages')).toBe(0)
    expect(requestCount('POST', path + '/runs/generation')).toBe(0)
  })

  it('reuses chat requirements in the form and saves edits before switching back', async () => {
    let current = turn.trip
    fetchMock.mockImplementation((url, init) => {
      if (url.includes('/messages?')) return answer([])
      if (url.endsWith('/itineraries')) return answer({}, 404)
      if (init.method === 'PATCH') {
        const changes = JSON.parse(String(init.body)).requirements
        expect(changes).toEqual({ duration_days: 5 })
        current = draft({ ...requirements, origin: 'Delhi', duration_days: 5 })
      }
      return answer(current)
    })
    show('/trips/' + tripId)
    fireEvent.click(await screen.findByRole('button', { name: 'Use questionnaire' }))
    expect((screen.getByRole('textbox', { name: 'Where are you leaving from?' }) as HTMLInputElement).value).toBe('Delhi')
    fireEvent.change(screen.getByRole('spinbutton', { name: 'How many days is the trip?' }), { target: { value: '5' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save draft and switch to chat' }))
    expect(await screen.findByRole('heading', { name: 'Trip conversation' })).toBeTruthy()
    expect(screen.getByText('5 days')).toBeTruthy()
    expect(screen.getByText('Delhi')).toBeTruthy()
    expect(requestCount('POST', path + '/messages')).toBe(0)
  })
})

it('opens a generated trip from the existing list without starting another generation', async () => {
  fetchMock.mockImplementation(url => {
    if (url.includes('limit=12')) return answer({ items: [confirmed()], total: 1, offset: 0, limit: 12 })
    if (url.includes('/messages?')) return answer([])
    if (url.includes('/itineraries')) return answer(completion)
    return answer(confirmed())
  })
  show('/')
  fireEvent.click(await screen.findByRole('link', { name: /Jaipur From Delhi/ }))
  expect(await screen.findByText(/Version 1/)).toBeTruthy()
  expect(requestCount('POST', path + '/runs/generation')).toBe(0)
})

it.each(['train', 'bus', 'hired_taxi'] as const)('explicitly clears saved car details when changing to %s', (mode) => {
  const transport: NonNullable<Requirements['transport']> = {
    return_required: false, local_modes: ['walking'], intercity: { outbound: { mode: 'own_car', strength: 'preferred' }, return: null },
    vehicle: { use_locally: false, fuel_type: 'petrol', mileage_km_per_litre: '15', fuel_price_inr_per_litre: null, tolls_inr: null, parking_inr: null },
  }
  const previous = { ...ready, transport }
  const next = { ...previous, transport: { ...transport, intercity: { outbound: { mode, strength: 'preferred' as const }, return: null } } }
  expect(requirementsPatch(previous, next)).toEqual({ transport: { intercity: { outbound: { mode } }, vehicle: null } })
  const explicitLocal = { ...transport, vehicle: { ...transport.vehicle!, use_locally: true } }
  expect(requirementsPatch({ ...previous, transport: explicitLocal }, { ...next, transport: { ...next.transport, vehicle: explicitLocal.vehicle } }))
    .toEqual({ transport: { intercity: { outbound: { mode } } } })
})

it('preserves explicit local car and other transport choices after intercity changes', async () => {
  fetchMock.mockImplementation((url, init) => {
    if (url.includes('/messages?')) return answer([])
    if (url.endsWith('/itineraries')) return answer({}, 404)
    if (init.method === 'PATCH') return answer(draft(ready))
    return answer(draft(ready))
  })
  show('/trips/' + tripId + '?mode=guided')
  await screen.findByRole('heading', { name: 'Plan step by step' })
  fireEvent.click(screen.getByRole('button', { name: 'My own car' }))
  const car = screen.getByRole('checkbox', { name: 'My own car' }) as HTMLInputElement
  expect(car.checked).toBe(true)
  fireEvent.click(car)
  expect(car.checked).toBe(false)
  fireEvent.click(car)
  fireEvent.click(screen.getByRole('checkbox', { name: 'Walking' }))
  fireEvent.click(screen.getByRole('button', { name: 'Bus' }))
  expect(car.checked).toBe(true)
  expect((screen.getByRole('checkbox', { name: 'Walking' }) as HTMLInputElement).checked).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: 'Review my trip' }))
  await screen.findByText(/Trip details saved/)
  const [, init] = fetchMock.mock.calls.find(([, options]) => options.method === 'PATCH')!
  const transport = JSON.parse(String(init.body)).requirements.transport
  expect(transport.intercity.outbound.mode).toBe('bus')
  expect(transport.local_modes).toEqual(['walking'])
  expect(transport.vehicle.use_locally).toBe(true)
  expect(sessionStorage.getItem('traveller-auto-car:' + tripId)).toBeNull()
})

it('clears a previously saved automatic local-car default when reopening the editor', async () => {
  const transport: NonNullable<Requirements['transport']> = {
    return_required: true, intercity: { outbound: { mode: 'own_car', strength: 'preferred' }, return: null },
    local_modes: ['walking'], vehicle: { use_locally: true, fuel_type: null, mileage_km_per_litre: null,
      fuel_price_inr_per_litre: null, tolls_inr: null, parking_inr: null },
  }
  sessionStorage.setItem('traveller-auto-car:' + tripId, JSON.stringify(transport))
  fetchMock.mockImplementation((url, init) => {
    if (url.includes('/messages?')) return answer([])
    if (url.endsWith('/itineraries')) return answer({}, 404)
    if (init.method === 'PATCH') return answer(draft(ready))
    return answer(draft({ ...ready, transport }))
  })
  show('/trips/' + tripId + '?mode=guided')
  await screen.findByRole('heading', { name: 'Plan step by step' })
  fireEvent.click(screen.getByRole('button', { name: 'Taxi' }))
  expect((screen.getByRole('checkbox', { name: 'My own car' }) as HTMLInputElement).checked).toBe(false)
  expect((screen.getByRole('checkbox', { name: 'Walking' }) as HTMLInputElement).checked).toBe(true)
  expect(screen.queryByText('Fuel and driving costs')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Review my trip' }))
  await screen.findByText(/Trip details saved/)
  const [, init] = fetchMock.mock.calls.find(([, options]) => options.method === 'PATCH')!
  expect(JSON.parse(String(init.body)).requirements.transport).toEqual({
    intercity: { outbound: { mode: 'hired_taxi' } }, vehicle: null,
  })
})


it('requires an outbound mode and rejects past dates before confirmation', () => {
  const incomplete = { ...ready, transport: { ...ready.transport!, intercity: null },
    travel_dates: { precision: 'exact' as const, start_date: '2000-01-01' } }
  const errors = journeyReviewErrors(incomplete)
  expect(errors['transport.intercity.outbound.mode']).toBeTruthy()
  expect(errors['travel_dates.start_date']).toBeTruthy()
})

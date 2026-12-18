import type { LocalUsage, Category, ConfirmedExpense, ItineraryResult, Message, Property, RefinementResult, VehicleCosts, VersionSummary, WorkspaceRefinement, RequirementsPatch, Run, Trip, TripPage, Turn } from './contracts'

const base = (import.meta.env.DEV ? (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '') : '') + '/api/v1'

export type FieldIssue = { loc?: (string | number)[]; msg?: string; type?: string }

export class ApiError extends Error {
  constructor(readonly status: number, message: string, readonly code?: string, readonly issues: FieldIssue[] = []) {
    super(message)
  }
}

async function request<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  let response: Response
  try {
    response = await fetch(base + path, {
      method, credentials: 'include', signal,
      headers: { ...(method !== 'GET' && { 'X-Traveller-CSRF': '1' }), ...(body !== undefined && { 'Content-Type': 'application/json' }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch (error) {
    if (signal?.aborted) throw error
    throw new ApiError(0, 'Could not reach Traveller AI. Check your connection and try again.')
  }
  const payload = response.status === 204 ? undefined : await response.json().catch(() => undefined)
  if (!response.ok) {
    const detail = payload?.detail
    const message = Array.isArray(detail)
      ? detail.map((issue: {loc?: string[]; msg?: string}) => [issue.loc?.filter(part => part !== 'body').join(' › ').replaceAll('_', ' '), issue.msg].filter(Boolean).join(' — ')).join('\n')
      : typeof detail === 'string' ? detail : 'The request could not be completed.'
    throw new ApiError(response.status, response.status === 429 ? 'Planning quota reached. Please try again later.' : message, payload?.code, Array.isArray(detail) ? detail : [])
  }
  if (payload === undefined && response.status !== 204) throw new ApiError(response.status, 'The server returned an unreadable response.')
  return payload as T
}

const tripPath = (id: string) => '/trips/' + encodeURIComponent(id)
const runPath = (id: string, run: string) => tripPath(id) + '/runs/' + encodeURIComponent(run)

export const api = {
  trips: (offset: number, signal?: AbortSignal) => request<TripPage>('/trips?limit=12&offset=' + offset, 'GET', undefined, signal),
  create: (destination: string) => request<Trip>('/trips', 'POST', { requirements: { destination } }),
  trip: (id: string, signal?: AbortSignal) => request<Trip>(tripPath(id), 'GET', undefined, signal),
  messages: (id: string, offset = 0, signal?: AbortSignal) => request<Message[]>(tripPath(id) + '/messages?limit=100&offset=' + offset, 'GET', undefined, signal),
  send: (id: string, text: string) => request<Turn>(tripPath(id) + '/messages', 'POST', { text }),
  update: (id: string, requirements: RequirementsPatch) => request<Trip>(tripPath(id), 'PATCH', { requirements }),
  confirm: (id: string) => request<Trip>(tripPath(id) + '/confirm', 'POST'),
  generate: (id: string, version?: number, usage?: LocalUsage) => request<Run>(tripPath(id) + '/runs/generation', 'POST', { ...usage, expected_version: version }),
  run: (id: string, run: string, signal?: AbortSignal) => request<Run>(runPath(id, run), 'GET', undefined, signal),
  events: (id: string, run: string) => new EventSource(base + runPath(id, run) + '/events', { withCredentials: true }),
  choose: (id: string, run: string, candidate_index: number) => request<Trip>(runPath(id, run) + '/destination', 'POST', { candidate_index }),
  expenses: (id: string, expected_version: number, expenses: ConfirmedExpense[]) =>
    request<RefinementResult>(tripPath(id) + '/expenses', 'PATCH', { kind: 'expenses', expected_version, expenses }),
  allocations: (id: string, expected_version: number, allocations: Record<Category, string> | null, reserve_rate?: string | null) =>
    request<RefinementResult>(tripPath(id) + '/allocations', 'PATCH', { kind: 'allocation', expected_version, allocations, reserve_rate }),
  refine: (id: string, expected_version: number, action: WorkspaceRefinement) =>
    request<RefinementResult>(tripPath(id) + '/refinement', 'POST', { ...action, expected_version }),
  history: (id: string, offset = 0, signal?: AbortSignal) =>
    request<VersionSummary[]>(tripPath(id) + '/itineraries/history?limit=20&offset=' + offset, 'GET', undefined, signal),
  restore: (id: string, expected_version: number, version: number) =>
    request<ItineraryResult>(tripPath(id) + '/itineraries/restore', 'POST', { expected_version, version }),
  totalBudget: (id: string, expected_version: number, amount: string) =>
    request<RefinementResult>(tripPath(id) + '/refinement', 'POST', {
      kind: 'requirements', expected_version, changes: { requirements: { budget: { amount } } },
    }),
  vehicle: (id: string, expected_version: number, vehicle: VehicleCosts) =>
    request<RefinementResult>(tripPath(id) + '/refinement', 'POST', { kind: 'vehicle', expected_version, vehicle }),
  accommodation: (id: string) => request<{ candidates: Property[]; gaps: string[] }>(tripPath(id) + '/accommodation-options', 'POST'),
  itinerary: (id: string, version?: number, signal?: AbortSignal) => request<ItineraryResult>(
    tripPath(id) + '/itineraries' + (version ? '/' + version : ''), 'GET', undefined, signal),
}

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : 'Something went wrong. Please try again.'
}

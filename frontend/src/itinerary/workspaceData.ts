import { ApiError } from '../api'
import type { Category, Component, Expense, ItineraryResult } from '../contracts'

export const categories: Record<Category, string> = {
  accommodation: 'Accommodation', intercity_transport: 'Intercity travel', local_transport: 'Local travel', food: 'Food',
}
export const components: Record<Component, { category: Category; label: string }> = {
  accommodation: { category: 'accommodation', label: 'Accommodation' },
  outbound_intercity: { category: 'intercity_transport', label: 'Journey there' },
  return_intercity: { category: 'intercity_transport', label: 'Journey back' },
  local_transport: { category: 'local_transport', label: 'Local travel' },
  food: { category: 'food', label: 'Food' },
}
const currency = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 0, maximumFractionDigits: 2 })
export const rupees = (amount: string | number) => currency.format(Number(amount))
export function expenseAmount(expense?: Expense) {
  if (!expense || expense.low == null || expense.high == null) return 'Unknown'
  return Number(expense.low) === Number(expense.high) ? rupees(expense.low) : rupees(expense.low) + '–' + rupees(expense.high)
}
export function expenseLabel(expense: Expense) {
  const labels = { source_backed: 'Researched estimate', ai_estimate: 'AI planning estimate',
    user_confirmed: 'Confirmed expense', mixed: 'Mixed estimate', unknown: 'Unknown', not_applicable: 'Not applicable' }
  return expense.provenance ? labels[expense.provenance]
    : { confirmed: 'Confirmed expense', partial: 'Estimate', unknown: 'Unknown', not_applicable: 'Not applicable', estimated: 'Estimate' }[expense.status]
}
export function workspaceError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.code === 'stale_version') return 'This itinerary has a newer version. Load it before making changes.'
    if (error.code === 'schedule_conflict') return 'This change does not fit the itinerary. Choose another option or keep the current plan.'
    if (error.status === 409 && error.message.includes('Select a verified accommodation')) return 'This stay is no longer available as an option. Find more stays and try again.'
    if (error.status === 409 && error.message.includes('do not fit')) return 'This change does not fit the day’s schedule. Choose another option.'
    if (error.status === 409 && error.message.includes('confirmed lodging booking')) return 'Review your confirmed accommodation booking before changing your stay.'
    if (error.status === 409 && error.message.includes('Allocations')) return 'Make the four amounts add up to the planned spending ceiling shown above.'
    if (error.status === 409) return 'The trip changed and these edits could not be saved. Load the latest itinerary and review the details.'
    if (error.status === 422) return 'Check the amounts and required fields, then try again.'
    if (error.status === 429 || error.code === 'quota_exhausted') return 'This feature has reached its usage limit. Try again later.'
    if (error.status === 0) return 'Could not reach Traveller AI. Check your connection and try again.'
  }
  return 'This action could not be completed. Please try again.'
}

export function publicLink(raw?: string | null) {
  try {
    const url = new URL(raw ?? '')
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url : null
  } catch { return null }
}

export type SavedItinerary = ItineraryResult & { itinerary: NonNullable<ItineraryResult['itinerary']>; version: number }
export function isSaved(result: ItineraryResult | null | undefined): result is SavedItinerary {
  return !!result?.itinerary && result.version != null
}
export type Save = (task: () => Promise<import('../contracts').RefinementResult>) => Promise<void>


import { useRef, useState } from 'react'
import { BedDouble, CircleDollarSign, Plus, Settings, Shield, TrainFront, Utensils, Wallet } from 'lucide-react'
import { Overlay } from '../ui'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import type { Booking, Category, Component, ConfirmedExpense, Expense } from '../contracts'
import { Mark, WorkspaceForm } from './WorkspaceForm'
import { categories, components, expenseAmount, expenseLabel, rupees, type SavedItinerary, type Save } from './workspaceData'

const assessments = { within_budget: 'Estimated within budget', potential_overrun: 'May exceed budget', over_budget: 'Above budget', incomplete: 'Costs incomplete' }
const names = Object.keys(categories) as Category[]
const colours = { accommodation: '#d5a64c', intercity_transport: '#427c9b', local_transport: '#779578', food: '#bd6a50' }
const categoryIcons = { accommodation: BedDouble, intercity_transport: TrainFront, local_transport: Wallet, food: Utensils }
const summaryAmount = (amount: string) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(Number(amount))
const countsFor = (booking: Booking, component: Component) =>
  booking.kind === 'intercity' ? component === booking.direction + '_intercity' : booking.kind === component

export function ExpenseSummary({ expense }: { expense?: Expense }) {
  if (!expense || expense.status === 'unknown') return <p>No estimate available yet.</p>
  return <div className="expense-display">
    <div><strong>{expense.status === 'not_applicable' ? '—' : expenseAmount(expense)}</strong><small>{expenseLabel(expense)}</small></div>
    {expense.status === 'partial' && <p>{rupees(expense.confirmed)} recorded. {expense.low == null ? 'The rest is unknown.' : 'The displayed range includes the recorded amount.'}</p>}
    {!!expense.assumptions.length && <details><summary>How this was estimated</summary><ul>{expense.assumptions.map(note => <li key={note}>{note}</li>)}</ul></details>}
  </div>
}

export function BudgetPanel({ id, snapshot, save, busy, readOnly = false }: { id: string; snapshot: SavedItinerary; save: Save; busy: boolean; readOnly?: boolean }) {
  const { budget, requirements } = snapshot.itinerary
  const version = snapshot.version
  const [panel, setPanel] = useState<'expense' | 'settings'>()
  const ceiling = Number(budget.planned_spending)
  const estimatedCategories = new Set(budget.expenses.filter(item => item.low != null && item.status !== 'not_applicable')
    .map(item => components[item.component].category)).size
  let position = 0
  const segments = names.map(name => {
    const start = position
    position += ceiling > 0 ? Number(budget.allocations[name]) / ceiling * 100 : 0
    return colours[name] + ' ' + start + '% ' + Math.min(100, position) + '%'
  })
  const allocationForm = useRef<HTMLFieldSetElement>(null)
  const contingency = useRef<HTMLInputElement>(null)
  const total = useRef<HTMLInputElement>(null)
  const navigate = useNavigate()
  const expenseFields = useRef<HTMLDivElement>(null)
  const [expenseChoice, setExpenseChoice] = useState<Component>('food')
  const record = requirements.confirmed_expenses?.find(item => item.component === expenseChoice)
  const matchingBookings = requirements.existing_bookings?.filter(booking => countsFor(booking, expenseChoice)) ?? []
  const plannedRemaining = Number(budget.planned_spending) - Number(budget.confirmed_total)

  return <section className="workspace-topic" aria-label="Budget">
    <div className="budget-heading"><div><h2>Trip budget</h2><p>Plan and track spending for your whole group.</p></div>
      {!readOnly && <button className="button secondary" onClick={() => setPanel('settings')}><Settings size={17} /> Budget settings</button>}
    </div>
    <div className="budget-overview">
      <div className="budget-totals">
        <section className="budget-total"><h3><Wallet size={20} /> Total group budget</h3><strong>{summaryAmount(budget.total)}</strong>
          <p><Shield size={17} /> {summaryAmount(budget.reserved_budget)} contingency reserve</p></section>
        <section className="budget-estimate"><h3><CircleDollarSign size={18} /> Estimated trip cost</h3>
          <strong>{budget.complete && budget.estimated_high != null
            ? (Number(budget.known_low) === Number(budget.estimated_high) ? summaryAmount(budget.estimated_high) : summaryAmount(budget.known_low) + ' – ' + summaryAmount(budget.estimated_high))
            : 'Full estimate unavailable'}</strong>
          <p>{estimatedCategories} of {names.length} categories with priced costs</p>
          {!budget.complete && estimatedCategories > 0 && <p>Known costs: {summaryAmount(budget.known_low)} – {summaryAmount(budget.known_high)}</p>}
          {budget.complete && <p>{assessments[budget.assessment]}</p>}{!budget.complete && <p className="small-note">{assessments[budget.assessment]}</p>}
        </section>
      </div>
      <section className="panel allocation-panel"><div className="allocation-chart"
          style={{ background: ceiling > 0 ? 'conic-gradient(' + segments.join(', ') + ')' : undefined }}>
        <div><strong>{summaryAmount(budget.planned_spending)}</strong><span>Planned ceiling</span></div></div>
        <div className="allocation-legend"><h3>Your planned allocation</h3><ul>{names.map(name => {
          const Icon = categoryIcons[name]
          const percentage = ceiling > 0 ? Math.round(100 * Number(budget.allocations[name]) / ceiling) : 0
          return <li key={name}><Icon size={17} color={colours[name]} /><span>{categories[name]}</span><strong>{summaryAmount(budget.allocations[name])}</strong><small>{percentage}%</small>
            <span className="allocation-track"><i style={{ width: percentage + '%', background: colours[name] }} /></span></li>
        })}</ul></div>
      </section>
    </div>
    <section className="spending-strip panel">
      <div><span>Confirmed expenses</span><strong>{summaryAmount(budget.confirmed_total)}</strong></div>
      <div><span>Remaining cash</span><strong>{summaryAmount(budget.remaining_budget)}</strong></div>
      <div><span>Remaining planned allowance</span><strong>{summaryAmount(String(plannedRemaining))}</strong></div>
      {!readOnly && <button className="button primary" onClick={() => setPanel('expense')}><Plus size={19} /> Add expense</button>}
    </section>
    <p className="small-note">Attraction tickets, paid activities, shopping and personal expenses are separate from this budget.</p>
    <div className="category-grid">{names.map(category => <section className="panel topic-panel" key={category}>
      <h3>{categories[category]}</h3><p className="allocated">Allocation {rupees(budget.allocations[category])}</p>
      {budget.expenses.filter(item => components[item.component].category === category).map(item =>
        <div key={item.component} className="expense-line">{category === 'intercity_transport' && <p>{components[item.component].label}</p>}<ExpenseSummary expense={item} /></div>)}
    </section>)}</div>
    {!readOnly && <>
    <Overlay title="Record an expense" open={panel === 'expense'} close={() => setPanel(undefined)}>
      <p>Enter the amount paid for the entire group and expense shown. A full amount replaces that estimate.</p>
      <p className="form-key"><span className="required-mark">*</span> Required fields</p>
      <WorkspaceForm busy={busy} label="Save expense" success="Expense saved." submit={async () => {
        const fields = expenseFields.current!
        const item: ConfirmedExpense = {
          id: record?.id ?? crypto.randomUUID(), category: components[expenseChoice].category, component: expenseChoice,
          direction: expenseChoice === 'return_intercity' ? 'return' : expenseChoice === 'outbound_intercity' ? 'outbound' : null,
          booking_id: fields.querySelector<HTMLSelectElement>('[name=booking]')?.value || null,
          amount: fields.querySelector<HTMLInputElement>('[name=amount]')!.value,
          coverage: fields.querySelector<HTMLSelectElement>('[name=coverage]')!.value as ConfirmedExpense['coverage'],
        }
        await save(() => api.expenses(id, version, [item]))
      }}>
        <label className="field full">What did you pay for? <select value={expenseChoice} onChange={e => setExpenseChoice(e.target.value as Component)}>
          {(Object.keys(components) as Component[]).filter(component =>
            budget.expenses.some(item => item.component === component && item.status !== 'not_applicable')
          ).map(component => <option key={component} value={component}>{components[component].label}</option>)}
        </select></label>
        <div className="full field-grid" ref={expenseFields} key={expenseChoice + version}>
          <label className="field">Amount paid (₹ for the group)<Mark /><input name="amount" type="number" min="0" step="0.01" defaultValue={record?.amount} required placeholder="e.g. 2400" /></label>
          <label className="field">Does this cover the whole expense?<Mark /><select name="coverage" defaultValue={record?.coverage ?? 'full'}>
            <option value="full">Yes, everything is paid</option><option value="partial">No, only part is paid</option>
          </select></label>
          {matchingBookings.length > 0 && <label className="field full">Related booking (optional)<select name="booking" defaultValue={record?.booking_id ?? ''}>
            <option value="">No specific booking</option>{matchingBookings.map(booking => <option key={booking.id} value={booking.id}>{booking.label}</option>)}
          </select></label>}
          <p className="small-note full">For a deposit or other partial payment, the unpaid portion may remain unknown.</p>
        </div>
      </WorkspaceForm>
    </Overlay>
    <Overlay title="Budget settings" open={panel === 'settings'} close={() => setPanel(undefined)}>
      <p className="form-key"><span className="required-mark">*</span> Required fields</p>
      <details className="topic-disclosure"><summary>Adjust spending allocations</summary>
        <p>Allocations are spending targets. The four amounts must add up to {rupees(budget.planned_spending)}.</p>
        <WorkspaceForm busy={busy} label="Save allocations" success="Allocations saved." submit={async () => {
          const values = Object.fromEntries(names.map(name => [name, allocationForm.current!.querySelector<HTMLInputElement>('[name=' + name + ']')!.value])) as Record<Category, string>
          await save(() => api.allocations(id, version, values))
        }}>
          <fieldset key={version} ref={allocationForm} className="full field-grid">{names.map(name => <label className="field" key={name}>{categories[name]} (₹)<Mark />
            <input required name={name} type="number" min="0" step="0.01" defaultValue={budget.allocations[name]} />
          </label>)}</fieldset>
        </WorkspaceForm>
      </details>
      <details className="topic-disclosure"><summary>Change contingency</summary>
        <p>The backend recalculates your spending ceiling and resets allocations to the default split. You can adjust them afterwards.</p>
        <WorkspaceForm busy={busy} label="Save contingency" success="Contingency updated." submit={async () => {
          await save(() => api.allocations(id, version, null, (Number(contingency.current!.value) / 100).toFixed(4)))
        }}>
          <label className="field">How much should be set aside (%)?<Mark /><input key={version} ref={contingency} type="number" min="0" max="100" step="0.01" required
            defaultValue={Math.round(Number(budget.contingency_rate) * 10000) / 100} /></label>
        </WorkspaceForm>
      </details>
      <details className="topic-disclosure"><summary>Change the total group budget</summary>
        <p>This saves a draft for review and confirmation. The current itinerary keeps its original budget.</p>
        <WorkspaceForm busy={busy} label="Review new budget" success="The total group budget is unchanged." submit={async () => {
          const result = await api.totalBudget(id, version, total.current!.value)
          if (result.status === 'confirmation_required') void navigate('/trips/' + id + '?mode=guided')
          else if (result.status !== 'unchanged') throw new Error('Could not save trip budget.')
        }}>
          <label className="field">New total for the whole group (INR)<Mark /><input ref={total} type="number" min="0.01" step="0.01" required defaultValue={budget.total} /></label>
        </WorkspaceForm>
      </details>
    </Overlay>
    </>}
  </section>
}

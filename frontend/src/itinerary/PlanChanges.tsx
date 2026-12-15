import { useId, useState } from 'react'
import { api } from '../api'
import type { Attraction, LocalMode, Pace } from '../contracts'
import { Mark, WorkspaceForm } from './WorkspaceForm'
import type { SavedItinerary, Save } from './workspaceData'

export function ReplaceAttraction({ id, version, attraction, alternatives, day, save, busy }: {
  id: string; version: number; attraction: Attraction; alternatives: Attraction[]; day: number; save: Save; busy: boolean
}) {
  const [candidateId, setCandidateId] = useState('')
  const chosen = alternatives.find(candidate => candidate.id === candidateId)
  const control = useId()
  return <details className="topic-disclosure attraction-change">
    <summary>Replace attraction</summary>
    <p>Choose a different visit for {attraction.name} on Day {day}. We’ll check if it fits the schedule.</p>
    <WorkspaceForm busy={busy} label="Replace this visit" success="Visit replaced." submit={() =>
      save(() => api.refine(id, version, {
        kind: 'replace_attraction', attraction_id: attraction.id, alternative_id: candidateId,
      }))}>
      <div className="field full">
        <label htmlFor={control}>Choose an alternative<Mark /></label>
        <select id={control} value={candidateId} onChange={event => setCandidateId(event.target.value)} required disabled={busy}>
          <option value="">Select a visit</option>
          {alternatives.map(candidate => <option key={candidate.id} value={candidate.id}>{candidate.name}</option>)}
        </select>
        {chosen && <p className="small-note">{chosen.duration_estimated ? 'Estimated visit' : 'Visit duration'} {chosen.visit_minutes} min. {chosen.description}</p>}
      </div>
    </WorkspaceForm>
  </details>
}

const modes: Record<LocalMode, string> = {
  walking: 'Walking', public_transport: 'Public transport', auto_rickshaw: 'Auto rickshaw', hired_taxi: 'Taxi',
  rental_car: 'Rental car', rental_scooter: 'Rental scooter',
}

export function PaceChange({ id, snapshot, save, busy }: {
  id: string; snapshot: SavedItinerary; save: Save; busy: boolean
}) {
  const [pace, setPace] = useState(snapshot.itinerary.requirements.preferences.pace ?? '')
  return <details className="topic-disclosure">
    <summary>Change sightseeing pace</summary>
    <WorkspaceForm busy={busy} label="Update pace" success="Pace updated." submit={() =>
      save(() => api.refine(id, snapshot.version, { kind: 'pace', pace: pace as Pace }))}>
      <label className="field full">How much should we fit into each day?<Mark />
        <select required value={pace} onChange={event => setPace(event.target.value)}>
          <option value="">Choose a pace</option><option value="relaxed">Relaxed — fewer stops, more downtime</option>
          <option value="balanced">Balanced — sightseeing with breaks</option><option value="fast">Packed — fit in more stops</option>
        </select>
      </label>
    </WorkspaceForm>
  </details>
}

export function LocalModeChange({ id, snapshot, save, busy }: {
  id: string; snapshot: SavedItinerary; save: Save; busy: boolean
}) {
  const [chosen, setChosen] = useState(() => snapshot.itinerary.local_modes.filter(mode => mode in modes) as LocalMode[])
  return <details className="topic-disclosure">
    <summary>Change local transport</summary>
    <p>Choose any options that suit you. Leave them empty for no preference.</p>
    {snapshot.itinerary.requirements.transport?.vehicle?.use_locally && <p>These choices leave your saved own-car preference in place.</p>}
    <WorkspaceForm busy={busy} label="Update local transport" success="Local transport updated." submit={() =>
      save(() => api.refine(id, snapshot.version, { kind: 'local_transport', modes: chosen }))}>
      <div className="checks full">{Object.entries(modes).map(([key, text]) => {
        const mode = key as LocalMode
        return <label key={mode}><input type="checkbox" checked={chosen.includes(mode)}
          onChange={event => setChosen(previous => event.target.checked ? [...previous, mode] : previous.filter(item => item !== mode))} />{text}</label>
      })}</div>
    </WorkspaceForm>
  </details>
}

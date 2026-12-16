# Traveller AI

Traveller AI is a zero-payment planner for domestic Indian travel. The planned
experience is one evidence-backed itinerary with interchangeable components.
The INR trip budget covers accommodation, transportation, and food.

## Project Status

Phase 5 is complete. Traveller AI supports anonymous trip ownership, conversational
discovery, explicit trip confirmation, itinerary generation, scoped refinement,
and immutable itinerary versions. Revision `0005` adds ownership, conversation
messages, and run tracking. Pre-existing trips remain unowned and inaccessible
through anonymous endpoints.

[Master implementation plan](docs/Traveller_AI_Master_Implementation_Plan.pdf)
defines the product scope and roadmap.

## Local development

From the repository root, install dependencies with
`python -m pip install -r requirements-dev.txt` and copy `.env.example` to
`.env` for local settings. Set `DATABASE_URL` for trip persistence.

- Start FastAPI with `python -m uvicorn api.main:app --reload`.
- Check the database revision with `python -m alembic current`.
- Apply migrations to the configured database with `python -m alembic upgrade head`.
  Alembic uses `DATABASE_DIRECT_URL` when set and falls back to `DATABASE_URL`.
- Run tests with `python -m pytest`. PostgreSQL tests use temporary schemas
  and run only when `TEST_DATABASE_URL` is set.

The FastAPI entry point and routes live in `api/`. Shared contracts, services,
and research live in `src/`. PostgreSQL access and migration history live in
`db/`. The commands here reflect the current layout.

The research executor requires Alembic revision `0003` and the corresponding
provider credentials in the backend environment. Durable public research
retention defaults to off. The research store's explicit opt-in currently
allows only attributed attraction names from pinned Wikivoyage revisions.
Tavily excerpts, model outputs, and raw provider payloads are excluded.

## Frontend local development

Use Node.js 22.12+ or 24 LTS with npm. In the root backend `.env`, set
`TRAVELLER_SESSION_COOKIE_SECURE=false` for local HTTP and keep
`http://localhost:5173` in `TRAVELLER_CORS_ORIGINS`. Start the backend from the repository root.

```powershell
.venv/Scripts/python.exe -m uvicorn api.main:app --reload
```

In a second terminal, install the locked frontend dependencies and start Vite.

```powershell
cd frontend
npm.cmd ci
npm.cmd run dev
```

Open `http://localhost:5173`. Use this hostname consistently so the browser
sends the same anonymous session cookie. Vite proxies `/api` to
`http://127.0.0.1:8000`. Copy `frontend/.env.example` to `frontend/.env` only
to override the proxy target or configure an API origin. A direct API origin
must allow the frontend's exact origin and be compatible with same-site cookies.
Keep provider credentials and database URLs in the backend environment only.

Phase 6A includes a compact guided trip form and a discovery conversation.
Both work on the same saved trip and lead to explicit confirmation, SSE progress
and the persisted itinerary workspace. The landing page offers both paths.
Review the saved essentials before confirming, or save a draft and switch to chat. Structured edits use
the requirements endpoint without invoking the LLM.
Runs started on this browser can be recovered while their saved run IDs remain
available. Itinerary maps and the full itinerary workspace are outside this phase.

Run `npm.cmd run typecheck`, `npm.cmd run lint`, `npm.cmd test` and
`npm.cmd run build` from `frontend/`. The frontend tests mock API calls. Once an itinerary is saved, open Trip assistant to ask about the plan or request a supported change. Use the workspace controls to replace a visit or stay, change sightseeing pace, or update local transport. Trip history opens older versions read-only. Restoring one creates a new current version and preserves previous versions.
The hero image is a resized rendition of [Hawa Mahal 2011](https://commons.wikimedia.org/wiki/File:Hawa_Mahal_2011.jpg)
by Marcin Bia?ek, licensed [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
The locally served [Amer Fort panorama](https://commons.wikimedia.org/wiki/File:Panorama_of_Amber_Fort.jpg)
is by Slyronit, [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
The locally served [Om Beach photo](https://commons.wikimedia.org/wiki/File:Om_beach_Gokarna.JPG)
is by Axis of eran, [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).
The application uses resized copies and crops them to fit each layout.


Generated trips open a day-by-day timeline and Leaflet map at
`/trips/{id}/itinerary`. The map uses the saved coordinates and geometry.
Solid lines show verified network geometry. Dashed straight connections
show approximate legs, and unavailable routes are omitted. The workspace has Budget, Accommodation, and Transport sections. Budget and
vehicle cost edits use the current saved version. Accommodation search runs
only on request and does not change the selected stay. The API does not
provide property-level prices in saved accommodation records, so category
estimates are shown separately.

The default basemap uses the public [OpenStreetMap standard tiles](https://operations.osmfoundation.org/policies/tiles/)
with visible attribution and normal browser caching. Set `VITE_MAP_TILE_URL`
and `VITE_MAP_ATTRIBUTION` in `frontend/.env` to use another suitable tile
service. Keep attribution visible and follow the selected provider's terms.

## Conversational API

Paths below are relative to `/api/v1/trips/{trip_id}`. Create a draft with
`POST /api/v1/trips`. The API uses an HTTP-only anonymous session cookie to scope
trip and itinerary access. Reuse the cookie on subsequent requests. Send
`X-Traveller-CSRF: 1` on write requests. Browser clients must include credentials
and come from an allowed origin. For local HTTP, set
`TRAVELLER_SESSION_COOKIE_SECURE=false` and use the same hostname for frontend and API.

- Send `POST /messages` with `{"text":"We're travelling from Delhi by train."}`.
  Use `GET /messages` for conversation history, the existing trip PATCH for structured
  edits, and `POST /confirm` to accept the current requirements. The assistant
  can ask for missing information or report which proposed changes need clarification.
  The trip must be confirmed before generation.
- Use `POST /runs/generation` to start generation. Poll `GET /runs/{run_id}` or
  subscribe to `GET /runs/{run_id}/events` for server-sent events (SSE).
  Reconnect with `Last-Event-ID` to resume progress without starting another run.
  The synchronous itinerary POST remains available. Regeneration requires the current `expected_version`.
- If generation returns ambiguous locations, send `POST /runs/{run_id}/destination`
  with `{"candidate_index":0}` after the user chooses. Review and confirm the resulting draft.
- Ask for an itinerary change through `POST /messages`, or send a structured
  `POST /refinement` with
  `{"kind":"replace_attraction","expected_version":1,"attraction_id":"?","alternative_id":"?"}`.
  Use `POST /runs/refinement` for progress events, `POST /accommodation-options` for additional
  accommodation, and `PATCH /expenses` or `PATCH /allocations` for budget changes.
- Read the current itinerary with `GET /itineraries` or a specific snapshot with
  `GET /itineraries/{version}`. List versions with `GET /itineraries/history`.
  Restore through `POST /itineraries/restore` with
  `{"version":1,"expected_version":2}`. Restoration copies the selected itinerary and
  requirements into a new current version and preserves prior versions.

## Known limitations for final evaluation

- Anonymous trip access depends on retaining the browser session cookie.
- API process restarts interrupt active background runs. The run status reports
  failure after its last progress update expires.
- Additional accommodation discoveries are process-local and expire after 30 minutes.
- Natural-language interpretation may occasionally require clarification or structured editing.

The Phase 4 itinerary quality limitations remain deferred until final evaluation.

- Accommodation candidates have uneven budget relevance. Category estimates
  do not establish the price or suitability of the selected property.
- Geographic grouping can leave long transfers, and nearby attractions within
  one complex can be treated as separate stops.
- Transportation and accommodation prices remain incomplete in some trips.
  Unsupported costs stay unknown.
- Arrival and departure days remain provisional when timings are unavailable.
- Live generation took 75.73 seconds for Gokarna and 89.02 seconds for Jaipur
  in the final acceptance run.

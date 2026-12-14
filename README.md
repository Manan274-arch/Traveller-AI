# Traveller AI

Traveller AI is a zero-payment planner for domestic Indian travel. The planned
experience is one evidence-backed itinerary with interchangeable components.
The INR trip budget covers accommodation, transportation, and food.

## Project Status

The FastAPI and PostgreSQL foundation supports trip drafts, confirmation, and
review of legacy trips. Keep the API local or private until trip ownership is
implemented. Phase 4 generates, routes, and budgets itineraries for confirmed
trips and stores their versions in PostgreSQL under Alembic revision `0004`.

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

## Known limitations for final evaluation

- Accommodation candidates have uneven budget relevance. Category estimates
  do not establish the price or suitability of the selected property.
- Geographic grouping can leave long transfers, and nearby attractions within
  one complex can be treated as separate stops.
- Transportation and accommodation prices remain incomplete in some trips.
  Unsupported costs stay unknown.
- Arrival and departure days remain provisional when timings are unavailable.
- Live generation took 75.73 seconds for Gokarna and 89.02 seconds for Jaipur
  in the final acceptance run.

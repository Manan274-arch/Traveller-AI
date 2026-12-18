# Traveller AI

Traveller AI helps plan single-destination trips within India. Start with a guided questionnaire or a conversation, review and confirm the same saved requirements, then generate a day-by-day itinerary with a map, accommodation options, transport and an indicative INR budget. Booking links open external sites. The application does not book travel, take payments or confirm availability.

![Traveller AI landing page with guided and conversational discovery](docs/screenshots/landing.png)

## What you can do

- Save an incomplete draft and switch between the questionnaire and conversation. Enter exact or approximate dates, outbound and return modes, accommodation preferences, existing bookings and constraints.
- Confirm requirements before generating. Follow progress over server-sent events (SSE). When a location is ambiguous, choose a candidate to reconfirm and resume generation.
- Explore a daily timeline, route map, accommodation leads and directional transport. Verified network routes and straight-line fallbacks have distinct map styles.
- Review a group budget covering accommodation, transport and food. The workspace distinguishes source-backed prices, indicative AI estimates, confirmed expenses and unknown costs.
- Refine selected visits, stays and costs. View immutable saved versions or restore an earlier one as a new current version.
- Reopen trips from the same browser using anonymous cookie ownership.

![Day-by-day itinerary and route map using synthetic test data](docs/screenshots/itinerary.png)

![Group budget and directional transport costs using synthetic test data](docs/screenshots/budget.png)

The workspace screenshots use a synthetic trip with map tiles disabled during the offline browser test.

## Architecture

React and TypeScript use Vite, Tailwind CSS and Leaflet. FastAPI manages HTTP, anonymous ownership, confirmation and SSE. Python services and Pydantic contracts live in `src/`. SQLAlchemy 2 and Psycopg 3 persist trips, itineraries, run state and usage counters in Neon PostgreSQL. Alembic manages schema changes.

The LangGraph in [itinerary_workflow.py](src/agent/itinerary_workflow.py) executes one admitted generation. The actual graph has three nodes. A bounded composition retry can reuse research. A successful itinerary snapshot is persisted before the run completes.

```mermaid
flowchart TD
    UI["React · confirm trip and submit generation"] --> API["FastAPI · owner, CSRF and run admission"]
    API --> START((START))
    START --> R["research · resolve geography, collect evidence, select candidates"]
    R -->|candidates ready| C["compose · structure visits, estimate missing rates, route and validate"]
    R -->|clarification or failure| F["finish · return explicit outcome"]
    C -->|bounded retry| C
    C -->|validated itinerary or terminal outcome| F
    F --> END((END))
    F -.-> PG[("PostgreSQL · saved itinerary versions and run state")]
    API -.-> SSE["SSE · browser progress and result"]
```

| Service | Role |
| --- | --- |
| Groq | Structured conversation, evidence interpretation, itinerary composition and indicative rates for missing costs |
| Tavily | Search and selective extraction for source-backed travel research |
| Geoapify | Indian place matching and structured attraction and accommodation discovery |
| OpenRouteService | Geocoding and route distance, duration and geometry where supported |
| Wikivoyage | Travel guide context |
| Open-Meteo | Weather when the trip falls within the supported forecast window |
| OpenStreetMap | Default browser map tiles and attribution |

Evidence validation and budget arithmetic run in Python. Provider budgets are enforced in PostgreSQL. Durable public research caching defaults to off. Its opt-in is limited to eligible attributed Wikivoyage data. Raw Tavily and model responses are excluded from durable research storage.

## Run locally

Use Python 3.11 (the current development environment uses 3.11.9), Node.js 22.12+ or 24 LTS, and PostgreSQL. From the repository root in PowerShell:

```powershell
py -3.11 -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

Fill in the database URL and the provider keys needed for generation. Use a development database and set `TRAVELLER_SESSION_COOKIE_SECURE=false` for local HTTP only. Apply migrations and start the API:

```powershell
.venv/Scripts/python.exe -m alembic heads
.venv/Scripts/python.exe -m alembic upgrade head
.venv/Scripts/python.exe -m alembic current
.venv/Scripts/python.exe -m uvicorn api.main:app --reload
```

In a second terminal:

```powershell
cd frontend
npm ci
npm run dev
```

Open `http://localhost:5173`. Vite proxies `/api` to `http://127.0.0.1:8000`. Use the same browser hostname consistently. FastAPI serves Swagger at `/docs` and health at `/api/v1/health`. The health route is a process check. Use Alembic or a separate read-only database probe to verify database connectivity.

### Environment

Keep backend credentials in the root `.env` for development or in the backend host's secret settings in production.

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | Runtime PostgreSQL URL with TLS. Neon pooled URLs are suitable for the application. |
| `DATABASE_DIRECT_URL` | Optional direct PostgreSQL URL for Alembic. The runtime URL is the fallback. |
| `GROQ_API_KEY`, `TAVILY_API_KEY`, `ORS_API_KEY`, `GEOAPIFY_API_KEY` | Server-side provider keys |
| `GROQ_MODEL`, `PROVIDER_TIMEOUT_SECONDS`, `PROVIDER_RETRIES` | Optional provider settings defined in [config.py](src/core/config.py) |
| `WIKIVOYAGE_CONTACT`, `RESEARCH_RETENTION_ENABLED` | Provider contact information and optional limited public-source retention |
| `TRAVELLER_CORS_ORIGINS` | JSON array of explicit origins. Defaults to the local Vite origin. |
| `TRAVELLER_SESSION_COOKIE_SECURE`, `TRAVELLER_DEBUG` | Secure cookies default to true. Debug defaults to false. |
| `TRAVELLER_DAILY_GENERATION_LIMIT` | Application-wide daily admission cap, default 4. Provider limits are separate. |
| `TEST_DATABASE_URL` | Dedicated PostgreSQL test URL. The suite creates and drops its own schemas. |
| `TRAVELLER_TEST_CHROME` | Optional Chrome executable path for the real-browser fixture test. |
| `DEV_API_TARGET` | Local Vite proxy override, set in `frontend/.env` if needed |
| `VITE_API_BASE_URL` | Optional direct API origin in Vite development. Production requests always use the relative `/api/v1` path. |
| `VITE_MAP_TILE_URL`, `VITE_MAP_ATTRIBUTION` | Optional public map tile provider and attribution |

Alembic revision `0005` is the current project head. Review the connected database and back it up before applying migrations in production. Pre-existing unowned trips remain inaccessible through anonymous endpoints.

### Verify

```powershell
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/python.exe -m pip check
git diff --check
cd frontend
npm test
npm run typecheck
npm run lint
npm run build
```

Set `TEST_DATABASE_URL` in the test shell to include PostgreSQL integration tests. Without it, those tests are skipped. Build the frontend and configure Chrome to run the mocked-provider browser check. The retained feasibility experiments are separate from normal tests and can consume provider quotas if executed.

### API workflow

Create a draft at `POST /api/v1/trips`. The routes below are relative to `/api/v1/trips/{trip_id}`. Reuse the anonymous HTTP-only cookie and send `X-Traveller-CSRF: 1` on writes. Browser requests include credentials and must satisfy the API's origin checks.

- Edit requirements with `PATCH` on the trip or `POST /messages`. Confirm with `POST /confirm`.
- Submit with `POST /runs/generation`. Poll `GET /runs/{run_id}` or read `GET /runs/{run_id}/events`. Use `Last-Event-ID` to reconnect to the existing run. For ambiguous geography, `POST /runs/{run_id}/destination` saves the selected candidate. The browser reconfirms and submits one successor.
- Refine via `POST /messages`, `POST /refinement` or `POST /runs/refinement`. Use `PATCH /expenses` and `PATCH /allocations` for structured budget changes.
- Retrieve `GET /itineraries`, `GET /itineraries/{version}` or `GET /itineraries/history`. Restore with `POST /itineraries/restore`, passing the target version and current `expected_version`.

## Deploy one Docker web service on Render

The Docker build uses Node 24 and `npm ci` for the frontend. The Python 3.11 runtime contains the compiled site, FastAPI and Alembic. A single Uvicorn worker serves both the UI and `/api/v1` on the same origin. A browser navigation to `/`, `/trips/{id}` or `/trips/{id}/itinerary` loads the SPA. JSON clients can still get API metadata at `/`. OpenAPI, API errors, health and SSE are served by their existing routes.

### Prepare an isolated Neon database

1. Create a new production Neon project or empty isolated branch and database. Keep the existing development database separate. In Neon, confirm the project, branch and database names before copying either connection string.
2. Store the **production** direct TLS URL as `DATABASE_DIRECT_URL` in a local environment file outside this repository. Use the same isolated database's pooled TLS URL for Render's `DATABASE_URL`.
3. Build the image and run Alembic once from a machine with Docker and network access to that isolated database. Use the env file from step 2. An empty database reports no current revision before the upgrade. Verify that the revision is `0005 (head)` and that Alembic finds no new operations afterward.

```powershell
docker build -t traveller-ai .
$migrationEnv = Read-Host "Absolute path to the isolated production migration environment file"
docker run --rm --env-file "$migrationEnv" traveller-ai python -m alembic current
docker run --rm --env-file "$migrationEnv" traveller-ai python -m alembic upgrade head
docker run --rm --env-file "$migrationEnv" traveller-ai python -m alembic current
docker run --rm --env-file "$migrationEnv" traveller-ai python -m alembic check
```

Free web services do not have a pre-deploy command. Run migrations explicitly outside the service before deploying new schema revisions. The image startup command does not migrate. [Render deployment steps](https://render.com/docs/deploys)

Trips, itinerary versions, conversations, run status and usage counters are stored in Neon. Do not attach a disk. Use the same production database across redeploys. A new database starts with an empty usage ledger. If reusing existing provider credentials, stop generation on the old deployment and either preserve the applicable counters or cut over after the shared quota windows, including the monthly window, have rolled over. Keep the provider limits in effect across environments.

### Render dashboard settings

Use `render.yaml` as a Blueprint or enter these settings under **New → Web Service**. Both paths can trigger an initial deploy during creation. Wait until you have verified the image and migrated the isolated database.

| Setting | Value |
| --- | --- |
| Service name | `traveller-ai` |
| Source and branch | This GitHub repository and your approved release branch |
| Language and instance type | **Docker**, **Free** |
| Region | **Singapore**, matching the Blueprint |
| Root directory and Docker context | Repository root, context `.` |
| Dockerfile path | `./Dockerfile` |
| Docker Command | Leave blank to use the image CMD |
| Health Check Path | `/api/v1/health` |
| Instances, disk and Auto-Deploy | One instance, no disk, **Off** |

Render supplies `PORT` (default `10000`). The image binds `0.0.0.0:$PORT` with one worker and reload disabled. See the [Render Docker guide](https://render.com/docs/docker), [Blueprint reference](https://render.com/docs/blueprint-spec) and [Free service limits](https://render.com/docs/free).

| Runtime environment variable | Render setting |
| --- | --- |
| `DATABASE_URL` | Pooled TLS URL for the isolated production Neon database |
| `GROQ_API_KEY`, `TAVILY_API_KEY`, `ORS_API_KEY`, `GEOAPIFY_API_KEY` | Set the server-side provider credentials in the dashboard |
| `TRAVELLER_CORS_ORIGINS` | JSON array containing the exact public HTTPS origin, for example `["https://traveller-ai.onrender.com"]`. Use the actual assigned hostname and omit the trailing slash. |
| `TRAVELLER_SESSION_COOKIE_SECURE` | `true` |
| `TRAVELLER_DEBUG` | `false` |
| `TRAVELLER_DAILY_GENERATION_LIMIT` | `4` |
| `RESEARCH_RETENTION_ENABLED` | `false` unless the eligible-source retention rules have been reviewed |
| `TRAVELLER_SERVE_FRONTEND` | `true`, inherited from the image |

Keep `DATABASE_DIRECT_URL` on the migration machine and keep `TRAVELLER_API_PREFIX` at its default `/api/v1`. The production frontend needs no Vite credentials or API host. The public service uses the existing host-only `Secure`, `HttpOnly`, `SameSite=Lax` session cookie, exact origins, and `X-Traveller-CSRF: 1` on writes. Keep the framework's bounded input fields and existing database-backed admission and provider quotas. The application does not set an overall HTTP body-size cap.

Before going public, smoke-test the local image with `docker run --rm -e PORT=10000 -p 127.0.0.1:10000:10000 traveller-ai`. Check the home page, a trip deep link, `/api/v1/health` and `/docs`. After the authorized Render deploy, verify HTTPS cookies and session isolation, database connectivity, CSRF rejection, and an SSE connection and reconnect on the same public hostname. The health endpoint checks the API process. It does not check Neon or provider connectivity. Free service cold starts and process restarts can delay or interrupt active runs.

## Known limitations

- Access depends on retaining the browser cookie. There is no account recovery, and the cookie expires after 30 days.
- An API restart can interrupt an active background run. Additional accommodation discoveries are process-local and expire after 30 minutes.
- Natural-language interpretation can require clarification or structured editing.
- Attraction grouping can lead to long transfers or multiple stops in a complex. Arrival and departure schedules are provisional when booking times are unknown.
- Geographic verification establishes location. Property fit, live availability and actual prices require independent verification. A category estimate does not establish a property's rate.
- Evidence gaps and provider limits can leave prices unknown. AI ranges are indicative, and generation latency varies with provider response times and routing.

The application uses resized and cropped reproductions of [Hawa Mahal 2011](https://commons.wikimedia.org/wiki/File:Hawa_Mahal_2011.jpg) by Marcin Białek and the [Amer Fort panorama](https://commons.wikimedia.org/wiki/File:Panorama_of_Amber_Fort.jpg) by Slyronit, both under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). The [Om Beach photo](https://commons.wikimedia.org/wiki/File:Om_beach_Gokarna.JPG) by Axis of eran is [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/). Keep map attribution visible and review the [OpenStreetMap tile usage policy](https://operations.osmfoundation.org/policies/tiles/) or the terms of the chosen tile service.

[Master implementation plan](docs/Traveller_AI_Master_Implementation_Plan.pdf)

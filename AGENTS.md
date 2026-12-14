
# Traveller AI — Project Instructions

## Project Objective
Build a zero-payment travel planner for domestic Indian travel. Generate one
grounded itinerary with interchangeable components, source-backed estimates,
manual booking links and conversational refinements. The INR group budget
covers accommodation, transportation and food.

[Traveller AI Master Implementation Plan](docs/Traveller_AI_Master_Implementation_Plan.pdf)
defines the approved scope and implementation sequence.

Do not implement actual bookings, live availability,
confirmed fares or payment processing.

## Technology Stack
- Python 3.11.9
- Backend: FastAPI, Pydantic, HTTPX
- LLM: Groq via langchain-groq
- Agent orchestration: LangGraph
- Database: Neon PostgreSQL
- ORM: SQLAlchemy 2
- Database driver: Psycopg 3
- Migrations: Alembic
- Research: Tavily, Wikivoyage, OpenRouteService
- Frontend: React, TypeScript, Vite, Tailwind CSS
- Deployment: Render and Cloudflare Pages
- Voice: Optional, implemented last

## Architecture
React UI -> FastAPI routes -> Service layer -> LangGraph
-> Research and LLM adapters.

Use SQLAlchemy repositories for database operations.
Centralize provider configuration and LLM initialization.
Keep API keys and credentials server-side.

## Implementation Sequence
0–2.5. Feasibility, FastAPI, PostgreSQL and trip requirements foundation
3. Research tools, caching and quotas
4. Planning, LangGraph and itinerary versions
5. Anonymous sessions, conversational discovery and refinements
6. Frontend
7. Deployment
8. Evaluation and optional voice

## Repository Structure
api/
    routes/
src/
    core/
    schemas/
    services/
    research/
    tools/
db/
    alembic/
    models/
    repositories/
frontend/
feasibility/
tests/
docs/

Create directories and files only when needed.

## Development Rules
- Implement one file at a time.
- Explain the purpose and concepts before implementation.
- Explain the execution flow after implementation.
- Do not proceed to the next file without user approval.
- Do not modify unrelated files without permission.
- Keep code simple, modular and interview-defensible.
- Avoid unnecessary abstractions and overengineering.
- Use type hints and descriptive variable names.
- Test individual components before integrating them.
- Explain newly introduced dependencies.
- Do not silently change architectural decisions.

## Constraints
- No paid APIs or billing activation.
- Verify external API access and free-tier limits before
  core implementation.
- No account login, OAuth or JWT.
- No Redis, vector databases or microservices.
- Docker only if explicitly required and approved.
- Never hardcode or commit API keys.
- Never fabricate research sources, prices or booking links.
- Clearly distinguish estimates from verified information.
- Preserve unchanged user constraints during follow-ups.
- Use bounded agent execution and deterministic validation.
- Handle API failures and quota exhaustion gracefully.

## Current Phase
Phase 3 research is complete through Alembic revision 0003. The Phase 3.5
repository layout and commands are documented in the README. Preserve the
feasibility scripts as experiment records.

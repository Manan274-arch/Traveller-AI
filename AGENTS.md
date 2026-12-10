
# Traveller AI — Project Instructions

## Project Objective
Build a zero-payment agentic AI travel planner that reduces
travel research time by generating up to three grounded,
constraint-aware itineraries with estimated costs, sources,
manual booking links and conversational refinements.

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
0. Environment setup and external API feasibility testing
1. FastAPI Backend Foundation
2. Basic Groq itinerary generation endpoint
3. PostgreSQL and persistence
4. Research tools, caching and quotas
5. LangGraph agent workflow
6. Advanced itinerary planning and validation
7. Anonymous sessions and conversational refinements
8. Frontend
9. Deployment
10. Optional voice integration and evaluation

## Repository Structure
backend/app/
    api/
    schemas/
    db/
    repositories/
    services/
    agent/
    tools/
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
Phase 0 is complete with documented limitations. Phase 1 — FastAPI Backend Foundation is next.

- Groq, Tavily, Wikivoyage and OpenRouteService passed independent and combined API integration tests.
- Combined itinerary validation failed due to missing source references and unrouted attractions.
- Improve cost calculation, booking links, itinerary diversity and evidence filtering during implementation.
- The observed ORS geocoding quota is 3,000 requests.
- Infrastructure testing is deferred until integration and deployment. Provider terms verification remains pending.

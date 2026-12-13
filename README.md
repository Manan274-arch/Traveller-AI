# Traveller AI

Traveller AI is a zero-payment planner for domestic Indian travel. The planned
experience is one evidence-backed itinerary with interchangeable components.
The INR trip budget covers accommodation, transportation, and food.

## Project Status

The FastAPI and PostgreSQL foundation supports trip drafts, confirmation, and
review of legacy trips. Keep the API local or private until trip ownership is
implemented. Research and itinerary generation are later phases.

[Master implementation plan](docs/Traveller_AI_Master_Implementation_Plan.pdf)
defines the product scope and roadmap.

Run the backend with `python -m uvicorn backend.app.main:app --reload` from the
repository root. Run tests with `python -m pytest`. The PostgreSQL tests use
temporary schemas and run only when `TEST_DATABASE_URL` is set.

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import pytest
from alembic import command
from sqlalchemy import inspect
from sqlalchemy.orm import sessionmaker

from db.repositories.research_quota import QuotaStore, RunQuotaError
from db.repositories.research_store import ResearchStore
from src.research.evidence import (
    ClaimProposal, EvidencePool, PublicDocument, Rejection, ResearchKind, Source, assess_claim, ground_claim, screen,
)
from src.tools.providers import Operation, ProviderError
from test_trip_postgres import migration_config, postgres_database  # shared isolated fixture


def document(title, quote, source_id="s", kind="guide"):
    return PublicDocument(title=title, text=quote, source=Source(
        id=source_id, url="https://example.com/guide", provider="tavily",
        source_type=kind, retrieved_at=datetime.now(UTC), attribution="Example",
    ))


@pytest.mark.parametrize("kind,claim,entity,quote,reason", [
    ("food", "food_price", "Jaipur", "Jaipur food ₹ 200–400 per person per day.", None),
    ("food", "food_price", "Jaipur", "Jaipur food ₹ 200–400 per day.", Rejection.PRICE_BASIS_MISSING),
    ("accommodation", "private_room", "Sample Inn", "Sample Inn in Jaipur offers private rooms.", None),
    ("accommodation", "accommodation_price", "budget hotels",
     "Jaipur budget hotels cost INR 1200–1800 per room per night.", None),
    ("outbound", "intercity_price", "Jaipur", "Delhi to Jaipur train fares INR 250–600 per person.", None),
    ("outbound", "intercity_price", "Jaipur", "Delhi to Jaipur train fares INR 250–600 one way.",
     Rejection.PRICE_BASIS_MISSING),
    ("outbound", "intercity_price", "Jaipur", "Jaipur to Delhi train fares INR 250–600 per person.",
     Rejection.ROUTE_NOT_SUPPORTED),
])
def test_grounding_reports_first_rejection_or_accepts_supported_evidence(kind, claim, entity, quote, reason):
    source = document("Jaipur guide", quote)
    scope = {"origin": "Delhi", "mode": "train"} if kind == "outbound" else {}
    candidate = ClaimProposal(source_id="s", entity=entity, claim=claim, quote=quote)
    result = assess_claim(candidate, source, kind=ResearchKind(kind), destination="Jaipur", **scope)
    if reason is not None:
        assert result == reason
    else:
        _, evidence = result
        assert evidence.span == quote
        assert evidence.source_id == source.source.id
    assert assess_claim(candidate.model_copy(update={"quote": quote + " Extra invented wording."}), source,
                        kind=ResearchKind(kind), destination="Jaipur", **scope) == Rejection.QUOTE_NOT_FOUND


def test_grounding_rejects_adjacent_prices_reversed_routes_and_excluded_fees():
    quote = "Jaipur entry fee INR 500-600. Jaipur food INR 200-400 per person per day."
    source = document("Jaipur guide", quote)
    item = ClaimProposal(source_id="s", entity="Jaipur", claim="food_price", quote=quote)
    assert ground_claim(item, source, kind=ResearchKind.FOOD, destination="Jaipur") is None
    safe = item.model_copy(update={"quote": "Jaipur food INR 200-400 per person per day."})
    _, evidence = ground_claim(safe, source, kind=ResearchKind.FOOD, destination="Jaipur")
    assert (evidence.low, evidence.high, evidence.unit) == (200, 400, "per_traveller_day")
    assert ground_claim(safe, source, kind=ResearchKind.ATTRACTIONS, destination="Jaipur") is None
    rail = "Jaipur to Delhi train tickets cost INR 210-900 per person."
    reverse = ClaimProposal(source_id="s", entity="Jaipur", claim="intercity_price", quote=rail)
    assert ground_claim(reverse, document("Jaipur train", rail), kind=ResearchKind.OUTBOUND,
                        origin="Delhi", destination="Jaipur", mode="train") is None


def test_independent_daily_estimates_coexist():
    rows = []
    for i, quote in enumerate(("Jaipur food INR 200-400 per person per day.",
                               "Jaipur food INR 300-550 per person per day.")):
        source = document("Jaipur food", quote, str(i))
        entity, evidence = ground_claim(ClaimProposal(
            source_id=str(i), entity="Jaipur", claim="food_price", quote=quote,
        ), source, kind=ResearchKind.FOOD, destination="Jaipur")
        rows.append((source.source, entity, evidence))
    pool = screen(EvidencePool(sources=[row[0] for row in rows], entities=[row[1] for row in rows],
                               evidence=[row[2] for row in rows]))
    assert {(item.low, item.high) for item in pool.evidence} == {(200, 400), (300, 550)}
    assert pool.conflicts == []


def test_research_migration_and_atomic_quota(postgres_database):
    engine, schema = postgres_database
    with engine.begin() as db:
        config = migration_config(db, schema)
        command.upgrade(config, "0002")
        command.upgrade(config, "head")
        assert {"research_cache", "usage_reservations", "research_evidence"} <= set(
            inspect(db).get_table_names(schema=schema)
        )
        # This engine belongs exclusively to the isolated schema fixture.
        previous_schema = db.dialect.default_schema_name
        try:
            db.dialect.default_schema_name = schema
            command.check(config)
        finally:
            db.dialect.default_schema_name = previous_schema
    sessions = sessionmaker(engine.execution_options(schema_translate_map={None: schema}))
    quota = QuotaStore(sessions)
    with quota.run() as meter:
        with pytest.raises(RunQuotaError):
            with quota.run():
                pytest.fail("overlapping run was admitted")

        def attempt(_):
            try:
                reservation = meter.reserve(Operation.TAVILY)
            except ProviderError as error:
                assert error.code == "quota_exhausted"
                return False
            meter.settle(reservation)
            return True

        with ThreadPoolExecutor(max_workers=3) as executor:
            assert sum(executor.map(attempt, range(12))) == 10
    with quota.run() as meter:
        reservation = meter.reserve(Operation.TAVILY, units=10)
        meter.settle(reservation, units=0)
        meter.settle(reservation, units=0)  # idempotent, no double refund
        meter.reserve(Operation.TAVILY, units=10)
        with pytest.raises(ProviderError, match="quota_exhausted"):
            meter.reserve(Operation.TAVILY)


def test_public_cache_freshness_and_retention(postgres_database):
    engine, schema = postgres_database
    with engine.begin() as db:
        command.upgrade(migration_config(db, schema), "head")
    sessions = sessionmaker(engine.execution_options(schema_translate_map={None: schema}))
    quote = "Jaipur food INR 200-400 per person per day."
    source = document("Jaipur food", quote)
    entity, evidence = ground_claim(ClaimProposal(source_id="s", entity="Jaipur", claim="food_price",
                                                  quote=quote), source, kind=ResearchKind.FOOD,
                                    destination="Jaipur")
    pool = EvidencePool(sources=[source.source], entities=[entity], evidence=[evidence])
    disabled = ResearchStore(sessions)
    enabled = ResearchStore(sessions, retention_enabled=True)
    disabled.put("food", pool)
    assert enabled.get("food") is None
    enabled.put("food", pool)
    assert enabled.get("food") is None

    listing = PublicDocument(title="Jaipur", text="Hawa Mahal", source=Source(
        id="wiki", url="https://en.wikivoyage.org/wiki/Special:PermanentLink/123", provider=Operation.WIKI,
        source_type="guide", retrieved_at=datetime.now(UTC), attribution="Wikivoyage contributors (CC BY-SA 4.0)",
    ))
    place, claim = ground_claim(ClaimProposal(source_id="wiki", entity="Hawa Mahal",
                                              claim="attraction", quote="Hawa Mahal"), listing,
                                kind=ResearchKind.ATTRACTIONS, destination="Jaipur")
    licensed = EvidencePool(sources=[listing.source], entities=[place], evidence=[claim])
    disabled.put("places", licensed)
    assert enabled.get("places") is None
    enabled.put("places", EvidencePool(sources=licensed.sources + pool.sources,
                                        entities=licensed.entities + pool.entities,
                                        evidence=licensed.evidence + pool.evidence))
    assert ResearchStore(sessions, retention_enabled=True).get("places") == licensed
    assert disabled.get("places") is None
    assert enabled.get("places", now=claim.expires_at) is None


def test_location_clarification_returns_only_admission_slot(postgres_database, monkeypatch):
    from db.models.research import UsageCounter
    from db.repositories.research_quota import period
    from src.core.config import settings

    engine, schema = postgres_database
    with engine.begin() as db:
        command.upgrade(migration_config(db, schema), "head")
    sessions = sessionmaker(engine.execution_options(schema_translate_map={None: schema}))
    monkeypatch.setattr(settings, "daily_generation_limit", 1)
    quota = QuotaStore(sessions)
    day = period(datetime.now(UTC), "day")
    with quota.run() as meter:
        reservation = meter.reserve(Operation.GEOCODE)
        meter.settle(reservation, units=1)
        meter.return_slot_for_clarification = True
    with sessions() as db:
        assert db.get(UsageCounter, "runs:" + day).used == 0
        assert db.get(UsageCounter, f"global:{Operation.GEOCODE}:day:{day}").used == 1
    with quota.run():
        pass
    with pytest.raises(RunQuotaError):
        with quota.run():
            pytest.fail("A completed generation must not be refunded")

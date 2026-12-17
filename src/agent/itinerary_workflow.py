"""One bounded research and composition graph per admitted generation."""
from collections.abc import Callable
from time import perf_counter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from db.repositories.research_store import ResearchStore
from src.planning.budget import calculate_budget, estimate_missing_rates, planning_rate_key
from src.planning.candidates import select_candidates
from src.planning.schedule import propose, schedule
from src.research.executor import ResearchExecutor, ResearchResult
from src.research.evidence import EvidencePool
from src.schemas.itinerary import CandidateCounts, Candidates, GenerationRequest, GenerationResult, Issue, LocalUsage
from src.schemas.trip import ConfirmedTripRequirements, unresolved_hard_constraints
from src.tools.providers import Providers, ProviderError


class State(TypedDict, total=False):
    research: ResearchResult
    candidates: Candidates
    attempts: int
    selected: int
    result: GenerationResult


def generate(trip: ConfirmedTripRequirements, request: GenerationRequest, providers: Providers,
             cache: ResearchStore, persist: Callable[[GenerationResult], GenerationResult], *, progress=None) -> GenerationResult:
    started = perf_counter()
    stage_seconds: dict[str, float] = {}
    if unresolved_hard_constraints(trip):
        return GenerationResult(status="generation_failed", issues=[
            Issue(code="constraints_need_review", detail="Review unresolved must-haves before generating.", blocking=True)
        ])

    verified_routes = {}
    retained_rates = {}
    estimation_attempted = False

    def research_node(state: State) -> State:
        executor = ResearchExecutor(providers, cache)
        if progress:
            progress("location_verification")
            research = executor.execute(trip, on_verified=lambda: progress("research"))
        else:
            research = executor.execute(trip)
        for field, resolution in (("origin", research.origin_resolution),
                                  ("destination", research.destination_resolution)):
            if not resolution or resolution.status != "ambiguous":
                continue
            return {"research": research, "result": GenerationResult(status="clarification_required",
                                               destination_query=getattr(trip, field), location_field=field,
                                               destination_resolution=resolution)}
        if not research.itinerary_ready:
            return {"research": research, "result": GenerationResult(status="generation_failed", issues=[
                Issue(code=gap.reason, detail={
                    "insufficient_verified_attractions": "Too few nearby places could be verified. Try a shorter trip, a nearby town, or a more specific destination.",
                    "origin_unresolved": "The starting location could not be verified. Add its state or district.",
                    "destination_unverified": "The destination could not be verified. Add its state or district.",
                }.get(gap.reason, gap.kind.value), blocking=gap.mandatory) for gap in research.gaps
            ] or [Issue(code="insufficient_research", detail="Verified locations are insufficient.", blocking=True)])}
        if progress:
            progress("candidate_selection")
        candidates = select_candidates(trip, research)
        if not candidates.attractions:
            return {"research": research, "candidates": candidates, "result": GenerationResult(status="generation_failed", issues=[
                Issue(code="no_suitable_attractions", detail="No relevant verified attractions.", blocking=True)
            ])}
        return {"research": research, "candidates": candidates}

    def compose_node(state: State) -> State:
        nonlocal estimation_attempted
        if progress:
            progress("itinerary_composition")
        attempts = state.get("attempts", 0) + 1
        before = perf_counter()
        budget = calculate_budget(trip, state["research"], request)
        stage_seconds["initial_budget"] = perf_counter() - before
        before = perf_counter()
        try:
            proposal = propose(providers, trip, state["candidates"], repair=attempts > 1,
                               research=state["research"], budget=budget, request=request)
        except ProviderError as exc:
            return {"attempts": attempts, "result": GenerationResult(status="generation_failed", issues=[
                Issue(code=exc.code, detail="Itinerary composition was unavailable.", blocking=True)
            ])}
        for rate in proposal.planning_rates:
            retained_rates.setdefault(planning_rate_key(rate), rate)
        proposal.planning_rates = list(retained_rates.values())
        stage_seconds["composition"] = stage_seconds.get("composition", 0) + perf_counter() - before
        valid_ids = {str(i) for i in range(1, min(20, len(state["candidates"].attractions)) + 1)}
        selected = len({ref for day in proposal.days for ref in day if ref in valid_ids})
        if (len(proposal.days) != trip.duration_days
                or any(ref not in valid_ids for day in proposal.days for ref in day)
                or (proposal.accommodation_id is not None and proposal.accommodation_id not in {
                    str(i) for i in range(1, len(state["candidates"].accommodation) + 1)
                })):
            return {"attempts": attempts, "result": GenerationResult(
                status="generation_failed", candidate_counts=CandidateCounts(selected=selected), issues=[
                    Issue(code="invalid_model_references", detail="Composition referenced an unknown candidate or day.",
                          blocking=True)
                ]
            )}
        if progress:
            progress("budget_calculation")
        if progress:
            progress("routing_and_scheduling")
        before = perf_counter()
        itinerary = schedule(trip, state["research"], state["candidates"], proposal, providers, budget, budget_request=request,
                             verified_routes=verified_routes)
        stage_seconds["routing_scheduling_and_validation"] = perf_counter() - before
        if progress:
            progress("validation")
        scheduled = sum(item.kind == "visit" for day in itinerary.days for item in day.activities)
        counts = CandidateCounts(selected=selected, scheduled=scheduled,
                                 alternatives=len(itinerary.attraction_alternatives))
        if any(issue.blocking for issue in itinerary.issues):
            return {"attempts": attempts, "result": GenerationResult(
                status="generation_failed", issues=itinerary.issues, candidate_counts=counts
            )}
        if not itinerary.budget.complete and not estimation_attempted:
            estimation_attempted = True
            before = perf_counter()
            for rate in estimate_missing_rates(providers, trip, request, itinerary.budget, state["research"],
                                               existing=itinerary.planning_rates, itinerary_days=itinerary.days):
                retained_rates.setdefault(planning_rate_key(rate), rate)
            itinerary.planning_rates = list(retained_rates.values())
            itinerary.budget = calculate_budget(trip, state["research"], request,
                                                itinerary_days=itinerary.days,
                                                planning_rates=itinerary.planning_rates)
            stage_seconds["budget_estimation"] = perf_counter() - before
        pool = state["research"].evidence
        price_records = [item.model_copy(update={"span": "", "applicability": item.applicability.model_copy(
            update={"condition": ""})}) for item in pool.evidence if item.low is not None
            and any(ref.id == item.id for ref in itinerary.evidence)]
        price_basis = EvidencePool(
            evidence=price_records,
            entities=[entity for entity in pool.entities if any(row.entity_id == entity.id for row in price_records)],
            sources=[source for source in pool.sources if any(row.source_id == source.id for row in price_records)],
        )
        return {"attempts": attempts, "result": GenerationResult(
            status="generated" if itinerary.budget.complete else "budget_incomplete", itinerary=itinerary,
            calculation_inputs=request, price_basis=price_basis,
            local_usage=LocalUsage.model_validate(request.model_dump(include=set(LocalUsage.model_fields))),
            local_price_basis=[item.model_copy(update={"span": "", "applicability": item.applicability.model_copy(
                update={"condition": ""})}) for item in state["research"].categories.local_transport
                if any(reference.id == item.id for reference in itinerary.evidence)],
            candidate_counts=counts,
        )}

    def next_step(state: State) -> str:
        result = state["result"]
        if result.itinerary:
            return "persist"
        repairable = {"invalid_model_references", "no_schedulable_attractions", "invalid_structured_output",
                      "empty_sightseeing_day"}
        blocking = {issue.code for issue in result.issues if issue.blocking}
        return "compose" if state["attempts"] == 1 and blocking and blocking <= repairable else "finish"

    def finish_node(state: State) -> State:
        result = state["result"]
        research = state.get("research")
        candidates = state.get("candidates")
        if research:
            counts = result.candidate_counts
            counts.researched = len(research.categories.attractions)
            counts.geographically_verified = sum(
                (location := research.locations.get(item.id)) is not None
                and location.status == "verified" and location.point is not None
                for item in research.categories.attractions
            )
            counts.lodging_rate_units = [item.unit for item in research.categories.category_rates if item.unit]
            counts.eligible = len(candidates.attractions) if candidates else 0
            counts.supplied = min(20, counts.eligible) if state.get("attempts") else 0
        result.stage_seconds = {**(research.stage_seconds if research else {}), **stage_seconds}
        result.latency_seconds = perf_counter() - started
        for operation, seconds, units, status in providers.attempts:
            row = result.usage.setdefault(operation.value, {
                "requests": 0, "reported_units": 0, "unreported_requests": 0, "seconds": 0, "http_errors": 0,
            })
            row["requests"] += 1
            row["reported_units"] += units or 0
            row["unreported_requests"] += units is None
            row["seconds"] += seconds
            row["http_errors"] += status is None or status >= 400
        if result.itinerary and progress:
            progress("persistence")
        if result.itinerary:
            before = perf_counter()
            result = persist(result)
            result.stage_seconds["persistence"] = perf_counter() - before
            result.latency_seconds = perf_counter() - started
        return {"result": result}

    graph = StateGraph(State)
    graph.add_node("research", research_node)
    graph.add_node("compose", compose_node)
    graph.add_node("finish", finish_node)
    graph.add_edge(START, "research")
    graph.add_conditional_edges("research", lambda state: "finish" if state.get("result") else "compose",
                                {"finish": "finish", "compose": "compose"})
    graph.add_conditional_edges("compose", next_step, {"persist": "finish", "finish": "finish", "compose": "compose"})
    graph.add_edge("finish", END)
    return graph.compile().invoke({})["result"]

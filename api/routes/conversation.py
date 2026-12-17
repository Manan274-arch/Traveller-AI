from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from api.conversation_schemas import ConversationTurn, Message, MessageInput
from api.ownership import AnonymousOwner
from db.models.conversation import ConversationMessage
from db.repositories.itinerary_repository import retrieve
from db.repositories.research_quota import RunQuotaError
from db.session import get_db
from src.core.exceptions import TripStateConflictError
from src.schemas.trip import TripRequirementsDraft, confirm_trip_requirements, planning_review_fields, clarification_questions
from src.services import conversation, refinement, trip_service
from src.tools.providers import ProviderError

router = APIRouter(prefix="/trips/{trip_id}/messages", tags=["Conversation"])
DatabaseSession = Annotated[Session, Depends(get_db)]


@router.get("")
def history(
    trip_id: UUID, owner: AnonymousOwner, db: DatabaseSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Message]:
    trip_service._require_trip(db, trip_id, owner=owner)
    rows = db.scalars(
        select(ConversationMessage).where(ConversationMessage.trip_id == trip_id)
        .order_by(ConversationMessage.created_at, ConversationMessage.id).offset(offset).limit(limit)
    )
    return [Message.model_validate(row) for row in rows]


@router.post("")
def send(trip_id: UUID, message: MessageInput, owner: AnonymousOwner, db: DatabaseSession) -> ConversationTurn:
    with db.begin():
        original = trip_service.get_trip(db, trip_id, owner=owner)
        if not hasattr(original, "requirements"):
            raise TripStateConflictError("Trip requirements are unavailable.")
        draft = TripRequirementsDraft.model_validate(original.requirements.model_dump())
        itinerary = retrieve(db, trip_id)
    updated = draft
    missing = []
    saved = []
    rejected = []
    itinerary_version = None
    modified = False
    plan = itinerary.itinerary if itinerary else None
    candidates = None
    if plan:
        candidates = {
            "scheduled": [{"day": day.number, "id": activity.attraction.id,
                           "name": activity.attraction.name[:80]}
                          for day in plan.days for activity in day.activities if activity.attraction][:20],
            "attraction_alternatives": [{"id": a.id, "name": a.name[:80]} for a in plan.attraction_alternatives],
            "accommodation_alternatives": [{"id": a.provider_id, "name": a.name[:80]}
                                           for a in plan.accommodation_alternatives],
        }
    outcome = "clarification_required"
    stage = "provider"
    try:
        proposal = conversation.interpret(
            message.text, draft.model_dump(mode="json", exclude_none=True, exclude_defaults=True,
                                           exclude={"existing_bookings", "confirmed_expenses"}), candidates,
        )
        if proposal.intent == "refinement":
            if plan is None or not itinerary.version:
                raise conversation.RefinementResolutionError(
                    "action", "missing_itinerary", "Generate an itinerary before requesting an itinerary change.",
                )
            stage = "action_validation"
            action = conversation.parse_refinement(proposal, itinerary.version, plan)
            change = refinement.refine(db, trip_id, owner, action)
            if change.status == "clarification_required":
                rejected = [{"stage": stage, "field": "action", "reason": "schedule_conflict"}]
            outcome = change.status
            itinerary_version = change.result.version if change.result else None
            modified = outcome in {"modified", "budget_incomplete"}
            reply = change.detail or (
                "The itinerary was updated. Some costs remain unknown." if outcome == "budget_incomplete"
                else "The itinerary was updated." if modified else "The itinerary is unchanged."
            )
        elif proposal.intent == "question":
            outcome = "answered"
            if itinerary and itinerary.itinerary:
                plan = itinerary.itinerary
                schedule = "; ".join(
                    f"Day {day.number}: " + ", ".join(a.title for a in day.activities if a.kind == "visit")
                    for day in plan.days
                )
                question = message.text.casefold()
                replies = []
                if any(word in question for word in ("hotel", "stay", "accommodation")):
                    replies.append(f"Selected accommodation: {plan.accommodation.name}." if plan.accommodation
                                   else "No accommodation has been selected.")
                if any(word in question for word in ("cost", "price", "budget", "expense")):
                    replies.append(
                        f"Budget: INR {plan.budget.total}. Known costs: INR {plan.budget.known_low}"
                        f" to {plan.budget.known_high}."
                        + (" Some costs are unknown." if not plan.budget.complete else "")
                    )
                reply = " ".join(replies) if replies else schedule
            else:
                reply = "There is no itinerary for this trip yet."
        elif proposal.intent == "ambiguous":
            rejected = [{"stage": "intent_resolution", "field": "intent", "reason": "ambiguous_or_unsupported"}]
            fallback = "Which scheduled visit or existing alternative should change?" if plan else "Which trip requirement should change?"
            reply = proposal.clarification.strip()[:350] or fallback
        else:
            stage = "requirements"
            updated, rejected = conversation.apply_discovery(draft, proposal)
            previous = draft.model_dump()
            saved = [key for key, value in updated.model_dump().items() if value != previous[key]]
            try:
                confirm_trip_requirements(updated)
            except ValidationError as exc:
                missing = list(dict.fromkeys(".".join(map(str, error["loc"])) or "requirements"
                                            for error in exc.errors()))
            missing = list(dict.fromkeys([*missing, *planning_review_fields(updated)]))
            clarify = list(dict.fromkeys([*missing, *(item["field"].removeprefix("requirements.")
                                                     for item in rejected)]))
            if clarify:
                reply = clarification_questions(clarify)
                if saved and rejected:
                    reply = "I saved the valid details. " + reply
            else:
                outcome = "confirmation_required"
                reply = "Review the trip requirements and confirm them before generating an itinerary."
    except (ProviderError, RunQuotaError) as exc:
        code = exc.code if isinstance(exc, ProviderError) else "quota_exhausted"
        details = [{"field": "interpretation", "reason": code, **item} for item in exc.diagnostics] if isinstance(exc, ProviderError) else [
            {"field": "interpretation", "reason": "quota_exhausted", **{key: str(value) for key, value in exc.diagnostics.items() if value is not None}}
        ]
        failure = "schema_validation" if code == "invalid_structured_output" else "provider"
        rejected = [{"stage": failure, **item} for item in details] or [
            {"stage": failure, "field": "interpretation", "reason": code},
        ]
        if failure == "schema_validation":
            reply = "Please restate the itinerary change or trip details you want me to apply."
        else:
            outcome = "provider_unavailable"
            if isinstance(exc, RunQuotaError):
                if exc.diagnostics.get("counter") == "concurrent_generation":
                    reply = "Another trip request is still running. Wait for it to finish, then resend your message."
                else:
                    reply = "The assistant has reached today's usage limit. Try again after 5:30 AM IST, or use the trip controls."
            elif code in {"quota_exhausted", "rate_limited"}:
                reply = "The assistant is at its usage limit. Try again later, or use the trip controls."
            else:
                reply = "I couldn't interpret that message right now. Try sending it again, or use the trip controls."
    except conversation.RefinementResolutionError as exc:
        rejected = [exc.diagnostic]
        reply = str(exc)
    except ValidationError as exc:
        rejected = [{"stage": stage, "field": ".".join(map(str, item["loc"])), "reason": item["type"]}
                    for item in exc.errors(include_input=False, include_context=False, include_url=False)]
        reply = "Specify the itinerary change and any required day, scheduled visit, or alternative."
    except TripStateConflictError as exc:
        if stage != "action_validation":
            raise
        rejected = [{"stage": stage, "field": "action", "reason": exc.code}]
        reply = str(exc)
    except ValueError:
        rejected = [{"stage": stage, "field": "interpretation", "reason": "invalid_value"}]
        reply = "Please clarify the change you want to make."

    with db.begin():
        trip = trip_service._require_trip(db, trip_id, owner=owner, for_update=True)
        if not modified and trip_service._response(trip) != original:
            raise TripStateConflictError("Trip requirements changed during this conversation turn.")
        result = trip_service._response(trip) if modified else original
        if updated != draft:
            result = trip_service._update(db, trip, {
                **trip_service._requirements_columns(updated), "status": "draft",
            })
        now = datetime.now(UTC)
        db.add(ConversationMessage(
            trip_id=trip_id, role="user", text=message.text, interaction={}, created_at=now,
        ))
        db.add(ConversationMessage(
            trip_id=trip_id, role="assistant", text=reply, created_at=now + timedelta(microseconds=1),
            interaction={"status": outcome, "missing": missing, "saved": saved, "rejected": rejected, "itinerary_version": itinerary_version},
        ))
    return ConversationTurn(status=outcome, reply=reply, missing=missing, saved=saved, rejected=rejected,
                            trip=result, itinerary_version=itinerary_version)

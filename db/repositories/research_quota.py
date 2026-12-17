"""PostgreSQL quota reservation; no external I/O while holding database locks."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from src.core.config import settings
from db.models.research import ResearchRun, UsageCounter, UsageReservation
from src.tools.providers import Operation, ProviderError

RUN_LIMITS = {
    Operation.GROQ: 6, Operation.TAVILY: 10, Operation.WIKI: 2, Operation.GEOCODE: 12,
    Operation.MATRIX: 2, Operation.DIRECTIONS: 12, Operation.GEOAPIFY: 4, Operation.WEATHER: 2,
}
# Conservative app ceilings. The provider/account may impose lower limits.
GLOBAL_LIMITS = {
    Operation.GROQ: {"day": 1000, "minute": 30},
    Operation.TAVILY: {"month": 900},
    Operation.WIKI: {"minute": 10},
    Operation.GEOCODE: {"day": 1000, "minute": 50},
    Operation.MATRIX: {"day": 500, "minute": 40},
    Operation.DIRECTIONS: {"day": 2000, "minute": 40},
    Operation.GEOAPIFY: {"day": 3000, "minute": 60, "second": 5},
    Operation.WEATHER: {"day": 9000, "hour": 4500, "minute": 500, "month": 270000},
}


def period(now: datetime, scope: str) -> str:
    formats = {
        "day": "%Y-%m-%d", "hour": "%Y-%m-%dT%H", "minute": "%Y-%m-%dT%H:%M",
        "second": "%Y-%m-%dT%H:%M:%S", "month": "%Y-%m",
    }
    return now.strftime(formats[scope])


def lock_counters(db: Session, keys: list[str]) -> dict[str, UsageCounter]:
    rows = {}
    # All reservations and settlements lock keys in the same order.
    for key in sorted(keys):
        db.execute(insert(UsageCounter).values(key=key, used=0).on_conflict_do_nothing())
        rows[key] = db.scalars(select(UsageCounter).where(UsageCounter.key == key).with_for_update()).one()
    return rows


class RunQuotaError(Exception):
    """No new research run can be admitted."""

    def __init__(self, message, *, counter=None, limit=None, used=None):
        super().__init__(message)
        self.diagnostics = {"counter": counter, "limit": limit, "used": used}


class QuotaStore:
    def __init__(self, sessions: sessionmaker[Session]):
        self.sessions = sessions

    @contextmanager
    def run(self, *, accommodation_follow_up: bool = False, conversation: bool = False, refinement: bool = False):
        run_id = uuid4()
        with self.sessions.begin() as db:
            now = datetime.now(UTC)
            bucket = "refinement" if refinement else "conversation" if conversation else ("accommodation-follow-up" if accommodation_follow_up else "runs")
            daily = f"{bucket}:{period(now, 'day')}"
            counters = lock_counters(db, ["run-admission", daily])
            active = db.scalar(select(ResearchRun.id).where(
                ResearchRun.finished.is_(False), ResearchRun.expires_at > now
            ).limit(1))
            limit = 12 if refinement else 30 if conversation else 4 if accommodation_follow_up else settings.daily_generation_limit
            if active is not None or counters[daily].used >= limit:
                raise RunQuotaError("research concurrency or daily generation limit reached",
                                    counter="concurrent_generation" if active is not None else "per_generation",
                                    limit=1 if active is not None else limit,
                                    used=1 if active is not None else counters[daily].used)
            counters[daily].used += 1
            db.add(ResearchRun(id=run_id, expires_at=now + timedelta(minutes=10)))
        meter = RunMeter(self.sessions, run_id, accommodation_follow_up=accommodation_follow_up, conversation=conversation, refinement=refinement)
        try:
            yield meter
        finally:
            with self.sessions.begin() as db:
                # Serialize settlement with admission; provider counters are never refunded.
                counters = lock_counters(db, ["run-admission", daily])
                row = db.get(ResearchRun, run_id, with_for_update=True)
                if row and not row.finished:
                    if bucket == "runs" and meter.return_slot_for_clarification:
                        counters[daily].used = max(0, counters[daily].used - 1)
                    row.finished = True


class RunMeter:
    def __init__(self, sessions: sessionmaker[Session], run_id: UUID, *, accommodation_follow_up: bool = False, conversation: bool = False, refinement: bool = False):
        self.sessions = sessions
        self.run_id = run_id
        self.accommodation_follow_up = accommodation_follow_up
        self.conversation = conversation
        self.refinement = refinement
        self.return_slot_for_clarification = False

    def token_headroom(self) -> int:
        """Read advisory headroom; admission still uses the locked counters."""
        now = datetime.now(UTC)
        ceilings = {f"groq-tokens:{scope}:{period(now, scope)}": cap
                    for scope, cap in (("minute", 8000), ("day", 200000))}
        with self.sessions() as db:
            used = dict(db.execute(select(UsageCounter.key, UsageCounter.used).where(
                UsageCounter.key.in_(ceilings))).all())
        return min(cap - used.get(key, 0) for key, cap in ceilings.items())

    def reserve(self, operation: Operation, units: int = 1, *, tokens: int = 0) -> UUID:
        if units <= 0 or tokens < 0 or (tokens and operation != Operation.GROQ):
            raise ValueError("invalid usage reservation")
        now = datetime.now(UTC)
        request_key = f"run:{self.run_id}:{operation}"
        limit = (1 if operation == Operation.GEOAPIFY else 0) if self.accommodation_follow_up else RUN_LIMITS[operation]
        if self.conversation:
            limit = int(operation == Operation.GROQ)
        if self.refinement and operation not in {Operation.MATRIX, Operation.DIRECTIONS}:
            limit = 0
        charges = {request_key: (units, limit, "units")}
        for scope, cap in GLOBAL_LIMITS[operation].items():
            charges[f"global:{operation}:{scope}:{period(now, scope)}"] = (units, cap, "units")
        if tokens:
            for scope, cap in (("minute", 8000), ("day", 200000)):
                charges[f"groq-tokens:{scope}:{period(now, scope)}"] = (tokens, cap, "tokens")
        with self.sessions.begin() as db:
            run = db.get(ResearchRun, self.run_id, with_for_update=True)
            if run is None or run.finished or run.expires_at <= datetime.now(UTC):
                raise ProviderError(operation, "run_expired")
            rows = lock_counters(db, list(charges))
            denied = []
            for key, (amount, cap, metric) in charges.items():
                if rows[key].used + amount <= cap:
                    continue
                scope = key.split(":")[2] if key.startswith("global:") else key.split(":")[1]
                counter = ("per_generation" if key.startswith("run:") else "monthly_credits"
                           if scope == "month" else f"{'tokens' if metric == 'tokens' else 'requests'}_per_{scope}")
                denied.append({"counter": counter, "limit": str(cap), "used": str(rows[key].used),
                               "requested": str(amount)})
            if denied:
                raise ProviderError(operation, "quota_exhausted", diagnostics=denied)
            for key, (amount, _, _) in charges.items():
                rows[key].used += amount
            reservation_id = uuid4()
            db.add(UsageReservation(id=reservation_id, run_id=self.run_id, operation=operation,
                                    charges={key: [amount, metric] for key, (amount, _, metric) in charges.items()}))
            return reservation_id

    def settle(self, reservation: object, *, units: int | None = None, tokens: int | None = None) -> None:
        if (units is not None and units < 0) or (tokens is not None and tokens < 0):
            raise ValueError("negative reconciled usage")
        with self.sessions.begin() as db:
            record = db.get(UsageReservation, reservation, with_for_update=True)
            if record is None or record.run_id != self.run_id:
                raise ValueError("unknown usage reservation")
            if record.settled:
                return
            measured = {"units": units, "tokens": tokens}
            changes = {
                key: measured[metric] - reserved
                for key, (reserved, metric) in record.charges.items() if measured[metric] is not None
            }
            rows = lock_counters(db, list(changes))
            for key, difference in changes.items():
                rows[key].used += difference
            # Unknown usage is charged pessimistically, including failures and timeouts.
            record.settled = True

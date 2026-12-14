"""Cache only screened public evidence; never persist trip input or raw responses."""

from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from backend.app.db.models.research import ResearchCache, ResearchEntity, ResearchEvidence, ResearchSource
from backend.app.research.evidence import ClaimType, EvidencePool, Source
from backend.app.research.geography import DestinationContext
from backend.app.tools.providers import Operation


class ResearchStore:
    def __init__(self, sessions: sessionmaker[Session], *, retention_enabled: bool = False,
                 retain_destination_context: bool = False):
        self.sessions = sessions
        self.retention_enabled = retention_enabled
        self.retain_destination_context = retain_destination_context

    def get(self, key: str, *, now: datetime | None = None) -> EvidencePool | None:
        value = self._get(key, now)
        if value is None:
            return None
        pool = EvidencePool.model_validate(value)
        return pool if all(self._retention_allowed(source) for source in pool.sources) else None

    def _get(self, key: str, now: datetime | None = None) -> dict | None:
        if not self.retention_enabled:
            return None
        with self.sessions() as db:
            item = db.get(ResearchCache, key)
            if item and item.expires_at > (now or datetime.now(UTC)):
                return item.data
        return None

    def get_destination(self, key: str) -> DestinationContext | None:
        if not self.retain_destination_context:
            return None
        value = self._get(key)
        return DestinationContext.model_validate(value) if value is not None else None

    def put_destination(self, key: str, destination: DestinationContext) -> None:
        if self.retention_enabled and self.retain_destination_context:
            with self.sessions.begin() as db:
                self._put(db, key, destination.model_dump(mode="json"), datetime.now(UTC) + timedelta(days=30))

    @staticmethod
    def _put(db: Session, key: str, data: dict, expires_at: datetime) -> None:
        db.execute(insert(ResearchCache).values(key=key, expires_at=expires_at, data=data)
                   .on_conflict_do_update(index_elements=[ResearchCache.key],
                                          set_={"data": data, "expires_at": expires_at}))

    @staticmethod
    def _retention_allowed(source: Source) -> bool:
        # Limit the current opt-in to attributed Wikivoyage listings from a pinned
        # revision. Tavily's terms do not grant rights to underlying publishers' text.
        parts = urlsplit(str(source.url))
        return (source.provider == Operation.WIKI and parts.scheme == "https"
                and parts.netloc == "en.wikivoyage.org" and "CC BY-SA" in source.attribution
                and parts.path.startswith("/wiki/Special:PermanentLink/")
                and parts.path.rsplit("/", 1)[-1].isdigit()
                and not (parts.query or parts.username or parts.password))

    def put(self, key: str, pool: EvidencePool) -> None:
        if not self.retention_enabled or not pool.evidence:
            return
        by_source = {item.id: item for item in pool.sources if self._retention_allowed(item)}
        evidence = [item for item in pool.evidence
                    if item.source_id in by_source and item.claim == ClaimType.ATTRACTION]
        if not evidence:
            return
        sources = {item.source_id for item in evidence}
        entities = {item.entity_id for item in evidence}
        public = EvidencePool(sources=[by_source[source] for source in sorted(sources)],
                              entities=[item for item in pool.entities if item.id in entities],
                              evidence=evidence)
        expiry = min(item.expires_at for item in evidence)
        with self.sessions.begin() as db:
            for source in public.sources:
                db.execute(insert(ResearchSource).values(
                    id=source.id, url=str(source.url), retrieved_at=source.retrieved_at,
                    data=source.model_dump(mode="json"),
                ).on_conflict_do_nothing())
            for entity in public.entities:
                db.execute(insert(ResearchEntity).values(
                    id=entity.id, data=entity.model_dump(mode="json"),
                ).on_conflict_do_nothing())
            for item in evidence:
                db.execute(insert(ResearchEvidence).values(
                    id=item.id, source_id=item.source_id, entity_id=item.entity_id,
                    expires_at=item.expires_at, data=item.model_dump(mode="json"),
                ).on_conflict_do_nothing())
            self._put(db, key, public.model_dump(mode="json"), expiry)

"""Public research records and durable usage counters, separate from trip payloads."""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.db.base import Base


class ResearchSource(Base):
    __tablename__ = "research_sources"

    id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    url: Mapped[str] = mapped_column(sa.Text)
    retrieved_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    data: Mapped[dict] = mapped_column(JSONB)


class ResearchEntity(Base):
    __tablename__ = "research_entities"

    id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    data: Mapped[dict] = mapped_column(JSONB)


class ResearchEvidence(Base):
    __tablename__ = "research_evidence"

    id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    source_id: Mapped[str] = mapped_column(sa.ForeignKey("research_sources.id"), index=True)
    entity_id: Mapped[str] = mapped_column(sa.ForeignKey("research_entities.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), index=True)
    data: Mapped[dict] = mapped_column(JSONB)


class ResearchCache(Base):
    __tablename__ = "research_cache"

    key: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), index=True)
    data: Mapped[dict] = mapped_column(JSONB)


class ResearchRun(Base):
    __tablename__ = "research_runs"

    id: Mapped[UUID] = mapped_column(sa.Uuid, primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), index=True)
    finished: Mapped[bool] = mapped_column(default=False)


class UsageCounter(Base):
    __tablename__ = "usage_counters"
    __table_args__ = (sa.CheckConstraint("used >= 0", name="ck_usage_used_nonnegative"),)

    key: Mapped[str] = mapped_column(sa.String(140), primary_key=True)
    used: Mapped[int] = mapped_column(sa.BigInteger, default=0)


class UsageReservation(Base):
    __tablename__ = "usage_reservations"

    id: Mapped[UUID] = mapped_column(sa.Uuid, primary_key=True)
    run_id: Mapped[UUID] = mapped_column(sa.ForeignKey("research_runs.id"), index=True)
    operation: Mapped[str] = mapped_column(sa.String(24))
    charges: Mapped[dict] = mapped_column(JSONB)
    settled: Mapped[bool] = mapped_column(default=False)

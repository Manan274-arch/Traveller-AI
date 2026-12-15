from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base


class Trip(Base):
    __tablename__ = "trips"
    __table_args__ = (
        sa.CheckConstraint("btrim(origin) <> ''", name="ck_trips_origin_nonblank"),
        sa.CheckConstraint("btrim(destination) <> ''", name="ck_trips_destination_nonblank"),
        sa.CheckConstraint("duration_days BETWEEN 1 AND 14", name="ck_trips_duration"),
        sa.CheckConstraint(
            "total_budget > 0 AND total_budget < 'Infinity'::numeric",
            name="ck_trips_budget",
        ),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_trips_currency"),
        sa.CheckConstraint("travellers >= 1", name="ck_trips_travellers"),
        sa.CheckConstraint(
            "jsonb_typeof(additional_destinations) = 'array'",
            name="ck_trips_additional_destinations_array",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(travel_preferences) = 'array'",
            name="ck_trips_travel_preferences_array",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(hard_constraints) = 'array'",
            name="ck_trips_hard_constraints_array",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'confirmed', 'legacy_needs_review')",
            name="ck_trips_requirements_status",
        ),
        sa.CheckConstraint(
            "(status = 'legacy_needs_review' AND requirements IS NULL "
            "AND origin IS NOT NULL AND duration_days IS NOT NULL "
            "AND total_budget IS NOT NULL AND currency IS NOT NULL AND travellers IS NOT NULL) "
            "OR (status IN ('draft', 'confirmed') AND requirements IS NOT NULL "
            "AND jsonb_typeof(requirements) = 'object' "
            "AND ((total_budget IS NULL AND currency IS NULL) "
            "OR (total_budget IS NOT NULL AND currency IS NOT NULL AND currency = 'INR')))",
            name="ck_trips_requirements_contract",
        ),
        sa.CheckConstraint(
            "status <> 'confirmed' OR (origin IS NOT NULL AND duration_days IS NOT NULL "
            "AND total_budget IS NOT NULL AND travellers IS NOT NULL)",
            name="ck_trips_confirmed_core",
        ),
        sa.CheckConstraint(
            "legacy_snapshot IS NULL OR jsonb_typeof(legacy_snapshot) = 'object'",
            name="ck_trips_legacy_snapshot_object",
        ),
    )

    id: Mapped[UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid4)
    owner_digest: Mapped[str | None] = mapped_column(sa.String(64), index=True)
    origin: Mapped[str | None] = mapped_column(sa.Text)
    destination: Mapped[str] = mapped_column(sa.Text)
    additional_destinations: Mapped[list[str]] = mapped_column(
        JSONB, server_default=sa.text("'[]'::jsonb")
    )
    start_date: Mapped[date | None]
    duration_days: Mapped[int | None] = mapped_column(sa.SmallInteger)
    total_budget: Mapped[Decimal | None] = mapped_column(sa.Numeric)
    currency: Mapped[str | None] = mapped_column(sa.String(3))
    travellers: Mapped[int | None] = mapped_column(sa.Integer)
    status: Mapped[str] = mapped_column(sa.String(24), server_default="legacy_needs_review")
    requirements: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    legacy_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    travel_preferences: Mapped[list[str]] = mapped_column(
        JSONB, server_default=sa.text("'[]'::jsonb")
    )
    hard_constraints: Mapped[list[str]] = mapped_column(
        JSONB, server_default=sa.text("'[]'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), onupdate=sa.func.now()
    )

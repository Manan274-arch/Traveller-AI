"""Store typed trip drafts alongside original trip records."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_CORE_TYPES = {
    "origin": sa.Text(),
    "duration_days": sa.SmallInteger(),
    "total_budget": sa.Numeric(),
    "currency": sa.String(3),
    "travellers": sa.Integer(),
}

_CHECKS = {
    "ck_trips_requirements_status": "status IN ('draft', 'confirmed', 'legacy_needs_review')",
    "ck_trips_requirements_contract": (
        "(status = 'legacy_needs_review' AND requirements IS NULL "
        "AND origin IS NOT NULL AND duration_days IS NOT NULL "
        "AND total_budget IS NOT NULL AND currency IS NOT NULL AND travellers IS NOT NULL) "
        "OR (status IN ('draft', 'confirmed') AND requirements IS NOT NULL "
        "AND jsonb_typeof(requirements) = 'object' "
        "AND ((total_budget IS NULL AND currency IS NULL) "
        "OR (total_budget IS NOT NULL AND currency IS NOT NULL AND currency = 'INR')))"
    ),
    "ck_trips_confirmed_core": (
        "status <> 'confirmed' OR (origin IS NOT NULL AND duration_days IS NOT NULL "
        "AND total_budget IS NOT NULL AND travellers IS NOT NULL)"
    ),
    "ck_trips_legacy_snapshot_object": (
        "legacy_snapshot IS NULL OR jsonb_typeof(legacy_snapshot) = 'object'"
    ),
}


def upgrade() -> None:
    op.add_column(
        "trips",
        sa.Column("status", sa.String(24), server_default="legacy_needs_review", nullable=False),
    )
    op.add_column("trips", sa.Column("requirements", JSONB(none_as_null=True)))
    op.add_column("trips", sa.Column("legacy_snapshot", JSONB(none_as_null=True)))
    for name, column_type in _CORE_TYPES.items():
        op.alter_column("trips", name, existing_type=column_type, nullable=True)
    op.alter_column("trips", "travellers", existing_type=sa.Integer(), server_default=None)
    for name, expression in _CHECKS.items():
        op.create_check_constraint(name, "trips", expression)


def downgrade() -> None:
    # Refuse to discard typed requirements or original records archived during review.
    op.execute("LOCK TABLE trips IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM trips WHERE status <> 'legacy_needs_review'
                       OR requirements IS NOT NULL OR legacy_snapshot IS NOT NULL) THEN
                RAISE EXCEPTION 'Cannot downgrade while typed trip requirements exist';
            END IF;
        END $$;
    """)
    for name in _CHECKS:
        op.drop_constraint(name, "trips", type_="check")
    op.alter_column("trips", "travellers", existing_type=sa.Integer(), server_default=sa.text("1"))
    for name, column_type in _CORE_TYPES.items():
        op.alter_column("trips", name, existing_type=column_type, nullable=False)
    for name in ("legacy_snapshot", "requirements", "status"):
        op.drop_column("trips", name)

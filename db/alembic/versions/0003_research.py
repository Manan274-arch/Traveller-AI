"""Add public research storage and provider quota accounting."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("research_sources",
                    sa.Column("id", sa.String(64), primary_key=True),
                    sa.Column("url", sa.Text(), nullable=False),
                    sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("data", JSONB, nullable=False))
    op.create_table("research_entities",
                    sa.Column("id", sa.String(64), primary_key=True),
                    sa.Column("data", JSONB, nullable=False))
    op.create_table("research_evidence",
                    sa.Column("id", sa.String(64), primary_key=True),
                    sa.Column("source_id", sa.String(64), sa.ForeignKey("research_sources.id"), nullable=False),
                    sa.Column("entity_id", sa.String(64), sa.ForeignKey("research_entities.id"), nullable=False),
                    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("data", JSONB, nullable=False))
    for field in ("source_id", "entity_id", "expires_at"):
        op.create_index(f"ix_research_evidence_{field}", "research_evidence", [field])
    op.create_table("research_cache",
                    sa.Column("key", sa.String(64), primary_key=True),
                    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("data", JSONB, nullable=False))
    op.create_index("ix_research_cache_expires_at", "research_cache", ["expires_at"])
    op.create_table("research_runs",
                    sa.Column("id", sa.Uuid(), primary_key=True),
                    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("finished", sa.Boolean(), nullable=False))
    op.create_index("ix_research_runs_expires_at", "research_runs", ["expires_at"])
    op.create_table("usage_counters",
                    sa.Column("key", sa.String(140), primary_key=True),
                    sa.Column("used", sa.BigInteger(), nullable=False),
                    sa.CheckConstraint("used >= 0", name="ck_usage_used_nonnegative"))
    op.create_table("usage_reservations",
                    sa.Column("id", sa.Uuid(), primary_key=True),
                    sa.Column("run_id", sa.Uuid(), sa.ForeignKey("research_runs.id"), nullable=False),
                    sa.Column("operation", sa.String(24), nullable=False),
                    sa.Column("charges", JSONB, nullable=False),
                    sa.Column("settled", sa.Boolean(), nullable=False))
    op.create_index("ix_usage_reservations_run_id", "usage_reservations", ["run_id"])


def downgrade() -> None:
    # Quota state is safety-relevant and must not be discarded silently.
    op.execute("LOCK TABLE research_sources, research_entities, research_evidence, research_cache, "
               "research_runs, usage_counters, usage_reservations IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM research_runs) OR EXISTS (SELECT 1 FROM usage_counters)
               OR EXISTS (SELECT 1 FROM research_sources) OR EXISTS (SELECT 1 FROM research_entities)
               OR EXISTS (SELECT 1 FROM research_cache) THEN
                RAISE EXCEPTION 'Cannot downgrade while research or quota records exist';
            END IF;
        END $$;
    """)
    for table in ("usage_reservations", "usage_counters", "research_runs", "research_cache",
                  "research_evidence", "research_entities", "research_sources"):
        op.drop_table(table)

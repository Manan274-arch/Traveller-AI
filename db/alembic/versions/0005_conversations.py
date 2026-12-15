"""Add anonymous trip ownership and conversation messages."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trips", sa.Column("owner_digest", sa.String(64), nullable=True))
    op.create_index("ix_trips_owner_digest", "trips", ["owner_digest"])
    op.create_table(
        "conversation_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(9), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("interaction", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_conversation_messages_trip_id", "conversation_messages", ["trip_id"])
    op.create_table(
        "itinerary_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("stages", JSONB(), nullable=False),
        sa.Column("outcome", JSONB(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_itinerary_runs_trip_id", "itinerary_runs", ["trip_id"])


def downgrade() -> None:
    op.drop_table("itinerary_runs")
    op.drop_table("conversation_messages")
    op.drop_index("ix_trips_owner_digest", table_name="trips")
    op.drop_column("trips", "owner_digest")

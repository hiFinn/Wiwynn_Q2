"""Add idempotent identities for durable system events."""
from alembic import op
import sqlalchemy as sa

revision = "0002_system_event_identity"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("audit_logs", sa.Column("event_id", sa.String(36), nullable=True))
    op.create_index("uq_audit_logs_event_id", "audit_logs", ["event_id"], unique=True)


def downgrade():
    op.drop_index("uq_audit_logs_event_id", table_name="audit_logs")
    op.drop_column("audit_logs", "event_id")

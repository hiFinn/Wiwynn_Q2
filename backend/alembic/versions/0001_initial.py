"""Create users, managed records, monitoring history and audit log tables."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def utc_column(name, **kwargs):
    return sa.Column(name, sa.DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql", "mariadb"), **kwargs)


def upgrade():
    op.create_table("users",
                    sa.Column("id", sa.Integer(), primary_key=True),
                    sa.Column("username", sa.String(64), nullable=False),
                    sa.Column("password_hash", sa.String(255), nullable=False),
                    sa.Column("role", sa.String(16), nullable=False),
                    sa.Column("is_active", sa.Boolean(), nullable=False),
                    sa.Column("token_version", sa.Integer(), nullable=False),
                    utc_column("created_at", nullable=False))
    op.create_index("ix_users_username", "users", ["username"], unique=True)
    op.create_table("data_records",
                    sa.Column("id", sa.Integer(), primary_key=True),
                    sa.Column("title", sa.String(200), nullable=False),
                    sa.Column("value", sa.Double(), nullable=False),
                    sa.Column("category", sa.String(64), nullable=False),
                    utc_column("timestamp", nullable=False),
                    sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
                    utc_column("created_at", nullable=False),
                    utc_column("updated_at", nullable=False))
    for name, columns in (("ix_data_records_category", ["category"]), ("ix_data_records_timestamp", ["timestamp"]),
                          ("ix_data_records_owner_id", ["owner_id"]), ("ix_records_category_timestamp", ["category", "timestamp"])):
        op.create_index(name, "data_records", columns)
    op.create_table("realtime_events",
                    sa.Column("id", sa.String(36), primary_key=True),
                    sa.Column("title", sa.String(200), nullable=False),
                    sa.Column("value", sa.Double(), nullable=False),
                    sa.Column("category", sa.String(64), nullable=False),
                    utc_column("timestamp", nullable=False),
                    sa.Column("anomaly", sa.Boolean(), nullable=False))
    for name, columns in (("ix_realtime_events_category", ["category"]), ("ix_realtime_events_timestamp", ["timestamp"]),
                          ("ix_realtime_events_anomaly", ["anomaly"]), ("ix_realtime_category_timestamp", ["category", "timestamp"])):
        op.create_index(name, "realtime_events", columns)
    op.create_table("audit_logs",
                    sa.Column("id", sa.Integer(), primary_key=True),
                    utc_column("timestamp", nullable=False),
                    sa.Column("level", sa.String(16), nullable=False),
                    sa.Column("action", sa.String(64), nullable=False),
                    sa.Column("actor_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
                    sa.Column("detail", sa.String(1000), nullable=False))
    for column in ("timestamp", "level", "action"):
        op.create_index("ix_audit_logs_" + column, "audit_logs", [column])


def downgrade():
    op.drop_table("audit_logs")
    op.drop_table("realtime_events")
    op.drop_table("data_records")
    op.drop_table("users")

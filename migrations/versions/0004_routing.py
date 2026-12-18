import sqlalchemy as sa
from alembic import op

revision = "0004_routing"
down_revision = "0003_key_controls"


def upgrade():
    op.add_column(
        "usage_logs",
        sa.Column("usage_estimated", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "routing_policies",
        sa.Column("strategy", sa.String(16), nullable=False, server_default="priority"),
    )
    op.add_column(
        "routing_policies", sa.Column("weight", sa.Integer(), nullable=False, server_default="1")
    )


def downgrade():
    op.drop_column("usage_logs", "usage_estimated")
    op.drop_column("routing_policies", "weight")
    op.drop_column("routing_policies", "strategy")

import sqlalchemy as sa
from alembic import op

revision = "0002_catalog"
down_revision = "0001_gateway"


def upgrade():
    op.create_table(
        "providers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=30), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "models",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("provider_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["providers.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider_id", "name"),
    )
    op.create_table(
        "routing_policies",
        sa.Column("team_id", sa.Integer(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("model_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["models.id"],
        ),
        sa.ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
        ),
        sa.PrimaryKeyConstraint("team_id", "priority"),
        sa.UniqueConstraint("team_id", "model_id"),
    )
    op.create_index("ix_usage_team_created", "usage_logs", ["team_id", "created_at"], unique=False)


def downgrade():
    op.drop_index("ix_usage_team_created", table_name="usage_logs")
    op.drop_table("routing_policies")
    op.drop_table("models")
    op.drop_table("providers")

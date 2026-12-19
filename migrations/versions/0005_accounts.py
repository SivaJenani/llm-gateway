import sqlalchemy as sa
from alembic import op

revision = "0005_accounts"
down_revision = "0004_routing"


def upgrade():
    op.create_table(
        "accounts",
        sa.Column("team_id", sa.Integer(), sa.ForeignKey("teams.id"), primary_key=True),
        sa.Column("username", sa.String(40), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(200), nullable=False),
    )


def downgrade():
    op.drop_table("accounts")

import sqlalchemy as sa
from alembic import op

revision = "0003_key_controls"
down_revision = "0002_catalog"


def upgrade():
    op.add_column("api_keys", sa.Column("expires_at", sa.DateTime(timezone=True)))
    op.add_column(
        "api_keys", sa.Column("tpm_limit", sa.Integer(), nullable=False, server_default="100000")
    )


def downgrade():
    op.drop_column("api_keys", "tpm_limit")
    op.drop_column("api_keys", "expires_at")

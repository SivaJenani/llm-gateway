"""Frozen schema of the pre-Alembic gateway."""

from datetime import datetime, timezone

from alembic import op
from alembic.autogenerate import compare_metadata
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, inspect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Team(Base):
    __tablename__ = "teams"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    monthly_budget_usd: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )  # None = unlimited
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    prefix: Mapped[str] = mapped_column(String(12))
    rpm_limit: Mapped[int] = mapped_column(Integer, default=60)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UsageLog(Base):
    """One row per gateway request. Never stores prompts or responses."""

    __tablename__ = "usage_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    api_key_id: Mapped[int] = mapped_column(ForeignKey("api_keys.id"))
    provider: Mapped[str | None] = mapped_column(String(30), nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(20))  # ok | failed
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    fallback_used: Mapped[bool] = mapped_column(Boolean, default=False)
    fallback_reason: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


revision = "0001_gateway"
down_revision = None


def upgrade():
    connection = op.get_bind()
    names = set(inspect(connection).get_table_names())
    if names.intersection(Base.metadata.tables):
        # Adopt only the complete legacy schema. Ignore unrelated application tables.
        from alembic.migration import MigrationContext

        ctx = MigrationContext.configure(
            connection,
            opts={
                "include_object": lambda obj, name, kind, reflected, other: kind != "table"
                or name in Base.metadata.tables,
            },
        )
        if compare_metadata(ctx, Base.metadata):
            raise RuntimeError("Existing gateway schema differs from the baseline")
    else:
        Base.metadata.create_all(connection, checkfirst=False)


def downgrade():
    Base.metadata.drop_all(op.get_bind(), checkfirst=False)

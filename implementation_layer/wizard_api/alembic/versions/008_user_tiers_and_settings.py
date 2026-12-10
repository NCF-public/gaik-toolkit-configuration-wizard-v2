"""wizard_users and wizard_settings: usage tiers, approvers and the admin's settings

Revision ID: 008
Revises: 007
Create Date: 2026-12-11

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "008"
down_revision: str | None = "007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _updated_at() -> sa.Column:
    return sa.Column(
        "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    # Nobody is given a row here: a user without one has the default tier, with
    # the caps of before (services/user_tiers.py).
    op.create_table(
        "wizard_users",
        sa.Column("owner_id", sa.String(255), primary_key=True),
        sa.Column("email", postgresql.JSONB(), nullable=True),
        sa.Column("tier", sa.String(16), nullable=False),
        sa.Column("approver", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("seen_as_admin", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("cap_usd", sa.Float(), nullable=True),
        sa.Column("own_cap_usd", sa.Float(), nullable=True),
        sa.Column(
            "preferences", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("own_key", postgresql.JSONB(), nullable=True),
        sa.Column("own_key_tail", sa.String(4), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        _updated_at(),
        sa.CheckConstraint("tier IN ('advanced', 'normal', 'lite')", name="ck_wizard_users_tier"),
    )
    op.create_table(
        "wizard_settings",
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("value", postgresql.JSONB(), nullable=True),
        sa.Column("secret", postgresql.JSONB(), nullable=True),
        sa.Column("updated_by", sa.String(255), nullable=True),
        _updated_at(),
    )


def downgrade() -> None:
    op.drop_table("wizard_settings")
    op.drop_table("wizard_users")

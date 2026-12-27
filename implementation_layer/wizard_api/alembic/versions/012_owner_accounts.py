"""owner_accounts: the sign-in accounts that own sessions, and their addresses' owner ids

Revision ID: 012
Revises: 011
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "012"
down_revision: str | None = "011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "owner_accounts",
        sa.Column("owner_id", sa.String(length=255), nullable=False),
        sa.Column("address_owner_id", sa.String(length=255), nullable=False),
        sa.Column("first_address_owner_id", sa.String(length=255), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("owner_id"),
    )
    op.create_index(
        op.f("ix_owner_accounts_address_owner_id"), "owner_accounts", ["address_owner_id"]
    )
    op.create_index(
        op.f("ix_owner_accounts_first_address_owner_id"),
        "owner_accounts",
        ["first_address_owner_id"],
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_owner_accounts_first_address_owner_id"), table_name="owner_accounts")
    op.drop_index(op.f("ix_owner_accounts_address_owner_id"), table_name="owner_accounts")
    op.drop_table("owner_accounts")

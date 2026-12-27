"""usage_totals.period_start: the period a user's spend counts for

Revision ID: 009
Revises: 008
Create Date: 2026-12-15

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "009"
down_revision: str | None = "008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("usage_totals", sa.Column("period_start", sa.Date(), nullable=True))
    # What users have spent so far counts for the current month, so the upgrade
    # itself gives nobody a fresh cap; the next period does.
    op.execute(
        "UPDATE usage_totals "
        "SET period_start = date_trunc('month', now() AT TIME ZONE 'UTC')::date "
        "WHERE scope = 'user'"
    )


def downgrade() -> None:
    op.drop_column("usage_totals", "period_start")

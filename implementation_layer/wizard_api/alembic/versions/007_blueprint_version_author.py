"""blueprint_versions.author and author_id: who made each version

Revision ID: 007
Revises: 006
Create Date: 2026-12-08

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "007"
down_revision: str | None = "006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # No default: nothing says who made the versions stored so far, so they
    # stay NULL and the API shows them as "unknown".
    op.add_column("blueprint_versions", sa.Column("author", sa.String(16), nullable=True))
    op.add_column("blueprint_versions", sa.Column("author_id", sa.String(255), nullable=True))
    op.create_check_constraint(
        "ck_blueprint_versions_author",
        "blueprint_versions",
        "author IS NULL OR author IN ('user', 'agent', 'system')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_blueprint_versions_author", "blueprint_versions", type_="check")
    op.drop_column("blueprint_versions", "author_id")
    op.drop_column("blueprint_versions", "author")

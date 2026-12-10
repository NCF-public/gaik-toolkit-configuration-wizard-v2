from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wizard_api.data_crypto import EncryptedJSON, EncryptedSecret
from wizard_api.models.base import Base


class WizardUser(Base):
    """What the organisation's admin gave one user, and what the user chose.

    Who may sign in and who is an admin is decided by the sign-in service, not
    here: ``seen_as_admin`` only records how the user last signed in, for the
    user list. A user without a row has the default tier (services/user_tiers).
    """

    __tablename__ = "wizard_users"

    #: The owner id the web app makes of the address (``owner_id.py``).
    owner_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    #: For the admin's user list and the names beside approvals; encrypted at rest.
    email: Mapped[str | None] = mapped_column(
        EncryptedJSON("wizard_users.email", none_as_null=True), nullable=True
    )
    #: advanced | normal | lite, as an admin gave it; None is the default one
    #: (``user_tiers.tier_of``).
    tier: Mapped[str | None] = mapped_column(String(16), nullable=True)
    approver: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    seen_as_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: The user cap the admin gave this user, in USD; None is the tier's cap.
    cap_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: The user's own, lower cap, in USD.
    own_cap_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    #: ``{"model": ..., "effort": ...}``: what the start view offers first.
    preferences: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    #: The user's own Anthropic API key. Never stored unencrypted.
    own_key: Mapped[str | None] = mapped_column(
        EncryptedSecret("wizard_users.own_key"), nullable=True
    )
    #: Its last four characters, for the page.
    own_key_tail: Mapped[str | None] = mapped_column(String(4), nullable=True)
    #: When the user first signed in; None for one who was only invited.
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

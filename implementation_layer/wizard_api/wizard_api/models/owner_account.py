from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from wizard_api.models.base import Base


class OwnerAccount(Base):
    """A sign-in account that has been here, and the address it came with.

    Both are owner ids the web app makes (``lib/owner-id.ts``): neither the
    account's id nor the address is stored. The operator commands find a
    person's sessions from their address with it.
    """

    __tablename__ = "owner_accounts"

    #: The owner id made of the account's own id: what owns the user's sessions.
    owner_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    #: The owner id made of the address the account last signed in with.
    address_owner_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    #: The one it first came with: who an id written down earlier is now
    #: (``owner_accounts.current_id``).
    first_address_owner_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    #: Set when an operator put the account's data back under its address.
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

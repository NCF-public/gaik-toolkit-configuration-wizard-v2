from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from wizard_api.models.base import Base


class CallTicket(Base):
    """Leave to call one address of the api without a signed-in user (services/call_tickets)."""

    __tablename__ = "call_tickets"

    #: SHA-256 of the ticket; the ticket itself is not kept.
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(255), nullable=False)
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    path: Mapped[str] = mapped_column(String(255), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )

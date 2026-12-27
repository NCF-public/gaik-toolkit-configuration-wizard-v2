import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from wizard_api.data_crypto import EncryptedJSON
from wizard_api.models.base import Base


class RunPackage(Base):
    """The package a session's latest test run was started on (services/run_changes).

    One row a session, replaced by each run. Here and not in the session's
    folder, where the agent writes: what the user is shown as changed must not
    depend on a file the agent can change.
    """

    __tablename__ = "run_packages"

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wizard_sessions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    # ``{"files": {path: {"sha256", "text"}}}``, encrypted at rest (data_crypto).
    content: Mapped[dict] = mapped_column(EncryptedJSON("run_packages.content"), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

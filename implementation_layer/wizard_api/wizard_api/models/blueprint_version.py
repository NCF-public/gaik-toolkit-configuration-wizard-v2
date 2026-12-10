import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from wizard_api.data_crypto import EncryptedJSON
from wizard_api.models.base import Base


class BlueprintVersion(Base):
    """Versioned blueprint JSON per session (S1-2)."""

    __tablename__ = "blueprint_versions"
    __table_args__ = (
        UniqueConstraint("session_id", "version", name="uq_blueprint_session_version"),
        CheckConstraint(
            "author IS NULL OR author IN ('user', 'agent', 'system')",
            name="ck_blueprint_versions_author",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("wizard_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    # Both encrypted at rest (data_crypto).
    content: Mapped[dict] = mapped_column(
        EncryptedJSON("blueprint_versions.content"), nullable=False, default=dict
    )
    # The agent's full draft (use_case.blueprint.json) this version was made
    # from; SQL NULL (not a JSON null, hence none_as_null) for a version made
    # from the reduced blueprint alone.
    draft: Mapped[dict | None] = mapped_column(
        EncryptedJSON("blueprint_versions.draft", none_as_null=True), nullable=True
    )
    # Who made the version: ``user`` (a save or edit through the API),
    # ``agent`` (the agent's own file, adopted after its turn or kept before a
    # user's write) or ``system`` (the seed a new session starts with). NULL for
    # a version saved before migration 007: it reads as ``unknown``.
    author: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # The owner id (``o_...``, owner_id.py) of the user who made a ``user``
    # version, as the request named them; never an e-mail address. NULL for
    # every other author and for a request that named nobody. Today only the
    # owner writes to a session, so it repeats the owner; it records the writer
    # for when more than one person can write to a session.
    author_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    session = relationship("WizardSession", back_populates="blueprint_versions")

"""Uploads the content check refused, and the files a reviewer allowed.

``upload_refusals`` keeps what a reviewer needs to decide on a refusal, never
the file itself: whose upload it was, where, its type, size and SHA-256, and
the check's category, severity and the level in force. Its id is the reference
the person is shown. An appeal adds the person's note and, for at most 14 days,
a copy of the file outside every session folder (``services/upload_refusals``).

``upload_allowances`` holds a reviewer's ``allow``: this owner may upload this
exact file (by SHA-256) without the content check; every other check still
runs. The operator command ``wizard_api.upload_review`` writes both decisions;
an admin role in the sign-in service can later do the same on these tables.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from wizard_api.data_crypto import EncryptedJSON
from wizard_api.models.base import Base

DECISION_ALLOWED = "allowed"
DECISION_UPHELD = "upheld"
MAX_APPEAL_NOTE_CHARS = 1000


class UploadRefusal(Base):
    __tablename__ = "upload_refusals"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    #: No foreign key: the record outlives a removed session.
    session_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    case_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    #: A content category, or ``too_large`` / ``uncheckable``.
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The level the category was refused at; 0 for a file that could not be checked.
    threshold: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    #: What the person wrote, encrypted at rest as the session's messages are.
    appeal_note: Mapped[str | None] = mapped_column(
        EncryptedJSON("upload_refusals.appeal_note", none_as_null=True), nullable=True
    )
    appealed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: The quarantined copy's file name under the review folder, while it is kept.
    quarantine_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: None (open), ``allowed`` or ``upheld``.
    decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class UploadAllowance(Base):
    __tablename__ = "upload_allowances"

    owner_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    refusal_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

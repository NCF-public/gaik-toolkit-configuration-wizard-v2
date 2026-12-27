from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from wizard_api.data_crypto import EncryptedSecret
from wizard_api.models.base import Base


class OrgSetting(Base):
    """One setting an admin changed in the interface (services/org_settings).

    A setting without a row has the value of its environment variable.
    """

    __tablename__ = "wizard_settings"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB(none_as_null=True), nullable=True)
    #: The model provider's key; never stored unencrypted, never given out.
    secret: Mapped[str | None] = mapped_column(
        EncryptedSecret("wizard_settings.secret"), nullable=True
    )
    #: The admin's owner id.
    updated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

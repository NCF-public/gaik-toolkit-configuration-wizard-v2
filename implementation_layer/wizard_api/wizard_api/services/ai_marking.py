"""Marks what the wizard hands out as AI-generated, in a form a machine can read.

A package or a session copy carries ``AI-GENERATED.json``, a download carries two
headers, and the BPMN diagram opens with a comment. The deployable package has one
marker in ``poc/`` and one at its root for the files beside it. The
marker is written when the package is handed out, over any file of that name the
package holds, so what it says comes from this service and not from the session.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import object_session

from wizard_api.models import WizardSession
from wizard_api.services import agent_service

MARKER_FILE = "AI-GENERATED.json"
GENERATOR = "GAIK Solution Wizard"
SCHEMA = "gaik.ai-generated/1"
#: The IPTC term for content made by a trained model.
DIGITAL_SOURCE_TYPE = "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"


def model(session: Any = None) -> str:
    """The model or models that wrote ``session``'s replies, else the session's own.

    Each stored reply names the model it was written on
    (``session_service.append_messages``): the one the session's tier gave it, or
    the one the user chose on their own key. A reply stored before replies named
    their model, and a session with none, goes by the model the session's agent
    runs on (``user_tiers.session_choice``), else the one agents use by default.
    Several models are named in the order they first wrote, comma separated; a
    reply a caller of the API wrote (``fromClient``) is no model's.
    """
    db = object_session(session) if isinstance(session, WizardSession) else None
    if db is None:
        deployment = agent_service.agent_model()
    else:
        from wizard_api.services import user_tiers

        deployment = user_tiers.session_choice(db, session)[0]
    metadata = getattr(session, "session_metadata", None) or {}
    models: list[str] = []
    for message in metadata.get("messages") or []:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        if message.get("fromClient"):
            continue
        name = str(message.get("model") or deployment)
        if name not in models:
            models.append(name)
    return ", ".join(models) or deployment


def marker(session: Any, content: str, now: datetime | None = None) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "ai_generated": True,
        "digital_source_type": DIGITAL_SOURCE_TYPE,
        "generator": GENERATOR,
        "generator_version": os.getenv("APP_VERSION", "dev"),
        "model": model(session),
        "content": content,
        "session_id": str(session.id),
        "blueprint_version": session.active_version,
        "exported_at": (now or datetime.now(UTC)).isoformat(timespec="seconds"),
    }


def marker_json(session: Any, content: str, **extra: Any) -> str:
    """The marker as the file holds it; ``extra`` adds fields after the standard ones."""
    return json.dumps({**marker(session, content), **extra}, indent=2) + "\n"


def headers(session: Any = None) -> dict[str, str]:
    return {"X-AI-Generated": "true", "X-AI-Model": model(session)}


#: How the diagram's comment starts; a diagram that has it is marked already.
_XML_MARK = "<!-- ai_generated: true;"


def mark_xml(xml: str, model_name: str | None = None) -> str:
    """The diagram with a comment after its declaration that says a model made it.

    A comment, not an element: every BPMN reader keeps the file valid, and a
    person who opens the file sees the line first. A diagram marked already,
    such as one the session kept, is returned as it is. ``model_name`` is what
    ``model`` gave for the session, else this deployment's model is named.
    """
    if _XML_MARK in xml:
        return xml
    # A user's model name may hold "--", which no XML comment may.
    named = (model_name or model()).replace("--", "- -")
    comment = f"{_XML_MARK} generator: {GENERATOR}; model: {named} -->"
    head, sep, tail = xml.partition("?>")
    if sep:
        return f"{head}{sep}\n{comment}{tail}"
    return f"{comment}\n{xml}"

"""Wizard session step and gate validation (S1-3)."""

from typing import Literal

GateStatus = Literal["pending", "approved", "rejected"]

GATE_KEYS = ("gate_1", "gate_2", "gate_3", "gate_4")
MIN_STEP = 1
MAX_STEP = 13

#: The user's answer to "may this session's data be stored for AIOps?", asked
#: when the session starts. Only a ``stored`` session's spans leave the pod
#: (``telemetry.RecordingGate``); a session nobody asked is not stored.
RECORDING_STORED = "stored"
RECORDING_NOT_STORED = "not_stored"
RECORDING_NOT_ASKED = "not_asked"

#: The recording notice the user answered. Version 1 said the text of messages
#: and replies is not stored; version 2 says it is. Version 3 says the same of
#: the text, and adds that audit records (``wizard_api.audit``) are kept with
#: either answer. Version 4 says the text is not stored, and the same of the audit
#: records. Version 5 says what version 3 does, and that summaries of the model's
#: reasoning are stored with the text. Versions 6 and 7 say what 3 and 5 do, and
#: that the content of the session's files is stored too, with a reviewer's
#: decisions and comments. Versions 8 and 9 say what 5 and 7 do, and that the
#: model's reasoning may be stored in full where it sends no summary of it.
#: A session keeps the version of its one answer, so text is stored only for a user who was told so.
NOTICE_WITHOUT_TEXT = 1
NOTICE_WITH_TEXT = 2
NOTICE_WITH_AUDIT = 3
NOTICE_WITH_AUDIT_WITHOUT_TEXT = 4
NOTICE_WITH_THINKING = 5
NOTICE_WITH_FILES = 6
NOTICE_WITH_THINKING_AND_FILES = 7
NOTICE_WITH_FULL_THINKING = 8
NOTICE_WITH_FULL_THINKING_AND_FILES = 9
#: The newest notice there is; an answer cannot name a later one.
NOTICE_LATEST = NOTICE_WITH_FULL_THINKING_AND_FILES
#: Whether each notice told the user that the text is stored. A new notice is
#: added here with what it says: a later number is not by itself a yes to text.
_NOTICE_NAMES_TEXT = {
    NOTICE_WITHOUT_TEXT: False,
    NOTICE_WITH_TEXT: True,
    NOTICE_WITH_AUDIT: True,
    NOTICE_WITH_AUDIT_WITHOUT_TEXT: False,
    NOTICE_WITH_THINKING: True,
    NOTICE_WITH_FILES: True,
    NOTICE_WITH_THINKING_AND_FILES: True,
    NOTICE_WITH_FULL_THINKING: True,
    NOTICE_WITH_FULL_THINKING_AND_FILES: True,
}


#: Whether each notice told the user that audit records are kept with either
#: answer. Notices 1 and 2 said that only id-less metrics and logs are.
_NOTICE_NAMES_AUDIT = {
    NOTICE_WITHOUT_TEXT: False,
    NOTICE_WITH_TEXT: False,
    NOTICE_WITH_AUDIT: True,
    NOTICE_WITH_AUDIT_WITHOUT_TEXT: True,
    NOTICE_WITH_THINKING: True,
    NOTICE_WITH_FILES: True,
    NOTICE_WITH_THINKING_AND_FILES: True,
    NOTICE_WITH_FULL_THINKING: True,
    NOTICE_WITH_FULL_THINKING_AND_FILES: True,
}

#: The notices that told the user that the model's reasoning may be stored in full.
_NOTICES_NAMING_FULL_THINKING = frozenset(
    {NOTICE_WITH_FULL_THINKING, NOTICE_WITH_FULL_THINKING_AND_FILES}
)
#: The notices that told the user that summaries of the model's reasoning are stored.
_NOTICES_NAMING_THINKING = _NOTICES_NAMING_FULL_THINKING | {
    NOTICE_WITH_THINKING,
    NOTICE_WITH_THINKING_AND_FILES,
}
#: The notices that told the user that the content of the session's files is stored.
_NOTICES_NAMING_FILES = frozenset(
    {NOTICE_WITH_FILES, NOTICE_WITH_THINKING_AND_FILES, NOTICE_WITH_FULL_THINKING_AND_FILES}
)


def audit_records_were_named(aiops_recording: str | None, notice_version: int | None) -> bool:
    """Whether the session's user answered a notice that named the audit records.

    The answer itself does not matter, stored or not: the notice says the
    records are kept with either. A session nobody has asked, one that answered
    an earlier notice, and a version this code does not know were told nothing
    of them: no record names such a session.
    """
    answered = aiops_recording in (RECORDING_STORED, RECORDING_NOT_STORED)
    return answered and _NOTICE_NAMES_AUDIT.get(notice_version, False)


def notice_offered() -> int:
    """The recording notice this deployment asks with: the one that says message
    text is stored only where the API stores it (``WIZARD_AIOPS_RECORD_TEXT``).

    Elsewhere the one that says it is not: a user is not told text is stored
    where it is not, and an answer given to that notice does not let text be
    stored if the switch is turned on later. Where the model's reasoning is stored
    too (``WIZARD_AIOPS_RECORD_THINKING``), or the content of files
    (``WIZARD_AIOPS_RECORD_FILE_CONTENT``), the one that says so. All name the
    audit records.
    """
    from wizard_api import config

    thinking = config.trace_thinking_enabled()
    if config.trace_file_content_enabled():
        return NOTICE_WITH_FULL_THINKING_AND_FILES if thinking else NOTICE_WITH_FILES
    if thinking:
        return NOTICE_WITH_FULL_THINKING
    return NOTICE_WITH_AUDIT if config.trace_text_enabled() else NOTICE_WITH_AUDIT_WITHOUT_TEXT


def text_may_be_stored(aiops_recording: str, notice_version: int) -> bool:
    """Whether the user allowed storing and the notice they answered named the text.

    A version this code does not know named nothing it can vouch for: no text.
    """
    return aiops_recording == RECORDING_STORED and _NOTICE_NAMES_TEXT.get(notice_version, False)


def thinking_may_be_stored(aiops_recording: str, notice_version: int) -> bool:
    """Whether the user allowed storing and the notice they answered named the
    summaries of the model's reasoning."""
    return aiops_recording == RECORDING_STORED and notice_version in _NOTICES_NAMING_THINKING


def full_thinking_may_be_stored(aiops_recording: str, notice_version: int) -> bool:
    """Whether the user allowed storing and the notice they answered said that the
    model's reasoning may be stored in full, not only as its summary."""
    return aiops_recording == RECORDING_STORED and notice_version in _NOTICES_NAMING_FULL_THINKING


def files_may_be_stored(aiops_recording: str, notice_version: int) -> bool:
    """Whether the user allowed storing and the notice they answered named the
    content of the session's files. A yes to the text of messages is not one."""
    return aiops_recording == RECORDING_STORED and notice_version in _NOTICES_NAMING_FILES


#: The step each gate sits on, mirroring the UI's GATE_STEP_TO_API. The browser
#: knew this and the server did not, so a step change that skipped a pending
#: gate was accepted: the agent could walk a session past Gate 1 while the user
#: was still looking at the approval button.
GATE_STEP_TO_KEY: dict[int, str] = {4: "gate_1", 9: "gate_2", 11: "gate_3", 13: "gate_4"}
#: And the other way: the step a gate is decided on.
GATE_KEY_TO_STEP: dict[str, int] = {key: step for step, key in GATE_STEP_TO_KEY.items()}


class GateNotApprovedError(Exception):
    """A step change would pass a gate the user has not approved."""

    def __init__(self, gate_key: str, gate_step: int, status: str) -> None:
        self.gate_key = gate_key
        self.gate_step = gate_step
        self.status = status
        super().__init__(
            f"{gate_key} (step {gate_step}) is {status}; "
            f"approve it before moving past step {gate_step}"
        )


def check_gates_for_step_change(
    current_step: int, new_step: int, gate_statuses: dict[str, str]
) -> None:
    """Refuse a forward step change that passes an unapproved gate.

    Moving *to* a gate step is how a session reaches the gate, so only moving
    *past* one is checked. Backward moves are never checked: going back to
    revise something is allowed, and the approval already given is kept (see
    ``update_session``), so the way forward stays open.
    """
    if new_step <= current_step:
        return
    for gate_step, gate_key in sorted(GATE_STEP_TO_KEY.items()):
        if current_step <= gate_step < new_step:
            status = gate_statuses.get(gate_key, "pending")
            if status != "approved":
                raise GateNotApprovedError(gate_key, gate_step, status)


def furthest_step_before_pending_gate(
    current_step: int, wanted_step: int, gate_statuses: dict[str, str]
) -> int:
    """How far forward a session may follow the agent: ``wanted_step``, or the
    first unapproved gate on the way there (reaching a gate is allowed, passing
    it is not). Backward or equal moves come back unchanged."""
    if wanted_step <= current_step:
        return wanted_step
    for gate_step, gate_key in sorted(GATE_STEP_TO_KEY.items()):
        if current_step <= gate_step < wanted_step:
            if gate_statuses.get(gate_key, "pending") != "approved":
                return gate_step
    return wanted_step


def default_gate_statuses() -> dict[str, str]:
    return {key: "pending" for key in GATE_KEYS}


def validate_step(step: int) -> None:
    if not MIN_STEP <= step <= MAX_STEP:
        raise ValueError(f"step must be between {MIN_STEP} and {MAX_STEP}")


def validate_gate_statuses(gate_statuses: dict[str, str]) -> None:
    unknown_keys = set(gate_statuses) - set(GATE_KEYS)
    if unknown_keys:
        raise ValueError(f"unknown gate keys: {sorted(unknown_keys)}")
    for key, value in gate_statuses.items():
        if value not in ("pending", "approved", "rejected"):
            raise ValueError(f"{key} must be one of: pending, approved, rejected (got {value!r})")


def merge_gate_statuses(current: dict[str, str], patch: dict[str, str]) -> dict[str, str]:
    validate_gate_statuses(patch)
    merged = {**default_gate_statuses(), **current, **patch}
    validate_gate_statuses(merged)
    return merged

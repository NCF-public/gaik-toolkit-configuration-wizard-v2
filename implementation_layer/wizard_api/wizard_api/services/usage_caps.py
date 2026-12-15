"""Spend caps per session, per user and per deployment month, and sessions per user.

The agent SDK reports what each query cost (its own estimate from its price
table, not the provider's bill). After every chat turn that cost is added to

- the session (``metadata["usage_cost_usd"]``), so it survives agent restarts;
- the user's row in ``usage_totals``, which a deleted session does not reduce
  (the caps of a user and their sessions are their tier's, ``user_tiers.caps``).
  It starts again from zero each period an admin has set (``period_start``);
- the deployment's row for the month (``usage_totals``, key ``YYYY-MM`` in UTC).

Before an agent is woken for a message, a cap that is already reached, or
leaves less than ``MIN_TURN_BUDGET_USD``, refuses it, and the agent is started
with the smallest amount any cap has left as its own budget (``reserve``), so
one long reply cannot run far past a cap. That budget is held against the
user's cap until the reply is charged, so replies in several sessions at once
cannot each spend what is left; a message whose share would be too small for a
reply waits for them instead (``UsageReservedError``). Once a session or a user has used
``WIZARD_COST_WARN_RATIO`` of its cap, the chat says so, once (``record_cost``).

Sessions in progress per user are counted before a session is created
(``claim_session``), under a lock on the user's row, and refused past
``WIZARD_MAX_SESSIONS_PER_USER``. A finished session (Gate 4 approved) holds no
place; a removed one gives its place back, not its spend.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import and_, case, false, func, literal, not_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from wizard_api import config
from wizard_api.models import UsageTotal, WizardSession
from wizard_api.session_state import GATE_KEYS

logger = logging.getLogger(__name__)

USER = "user"
DEPLOYMENT = "deployment"

#: Session metadata keys, written by the server only (SERVER_OWNED_METADATA_KEYS).
SESSION_COST_KEY = "usage_cost_usd"
SESSION_WARNED_KEY = "usage_warned"

#: The refusals, in the words the API gives; the web app shows its own in the
#: user's language, chosen by ``scope``.
REFUSALS = {
    "session": (
        "This session has reached its usage limit. Its work is kept; start a new session to go on."
    ),
    USER: "Your account has reached its usage limit.",
    DEPLOYMENT: "The wizard has reached its usage limit for this month.",
}

#: Said once in the chat when most of a cap is used, in the session's language.
NOTICES = {
    "session": {
        "fi": (
            "ℹ︎ Tämän session käyttörajasta on käytetty yli {pct} %. Hyväksy portit ja "
            "aja testiajo, ennen kuin raja täyttyy."
        ),
        "en": (
            "ℹ︎ Over {pct} % of this session's usage limit is used. Approve the gates and "
            "run the test before it is full."
        ),
    },
    USER: {
        "fi": "ℹ︎ Tunnuksesi käyttörajasta on käytetty yli {pct} %.",
        "en": "ℹ︎ Over {pct} % of your account's usage limit is used.",
    },
}


#: Below this much left, in USD, a message is refused as if the cap were reached:
#: a new agent's setup alone costs more, and the reply would stop at once.
MIN_TURN_BUDGET_USD = 0.1

#: While the user's other replies run, a message is refused as busy rather than
#: given less than this, in USD (about one reply): an agent started with less
#: stops partway and says the usage limit is reached, which it is not.
RESERVED_MIN_REPLY_USD = 1.0


class UsageCapError(RuntimeError):
    """A cap is reached. ``scope`` is ``session``, ``user`` or ``deployment``."""

    def __init__(self, scope: str, message: str | None = None):
        self.scope = scope
        super().__init__(message or REFUSALS[scope])


class UsageReservedError(RuntimeError):
    """What the user's cap leaves is held by their other replies still running."""

    def __init__(self) -> None:
        super().__init__(
            "Your other replies that are still running hold what is left of your usage "
            "limit. Send your message again when they are done."
        )


class SessionLimitError(RuntimeError):
    """The user has as many sessions as they may."""


def month(now: datetime | None = None) -> str:
    """The deployment's counting period: the calendar month in UTC, ``YYYY-MM``."""
    return (now or datetime.now(UTC)).strftime("%Y-%m")


def _months_on(day: date, months: int) -> date:
    """The same day ``months`` later (or earlier). Every month has the day: 28 at most."""
    years, month0 = divmod(day.month - 1 + months, 12)
    return day.replace(year=day.year + years, month=month0 + 1)


def period_start(now: datetime | None = None) -> date | None:
    """The first day (UTC) of the users' current period; None when their spend never resets."""
    today = (now or datetime.now(UTC)).astimezone(UTC).date()
    every = config.cap_reset()
    if every == "never":
        return None
    if every == "weekly":
        return today - timedelta(days=(today.isoweekday() - int(config.cap_reset_weekday())) % 7)
    start = today.replace(day=int(config.cap_reset_day()))
    if every == "monthly":
        return start if start <= today else _months_on(start, -1)
    start = start.replace(month=3 * ((today.month - 1) // 3) + 1)
    return start if start <= today else _months_on(start, -3)


def next_reset(now: datetime | None = None) -> date | None:
    """The day (UTC) the users' spend starts again from zero, or None for never."""
    start = period_start(now)
    if start is None:
        return None
    if (every := config.cap_reset()) == "weekly":
        return start + timedelta(days=7)
    return _months_on(start, 1 if every == "monthly" else 3)


def _stale(start: date | None):
    """SQL: the row's spend is of a period before the one that began on ``start``.

    A later start than that stays in force: after a change to a longer period,
    what was spent since counts on.
    """
    if start is None:
        return false()
    return or_(UsageTotal.period_start.is_(None), UsageTotal.period_start < start)


def users_spent(db: Session, now: datetime | None = None) -> dict[str, float]:
    """What each user has spent in the current period, by owner id."""
    spent = case((_stale(period_start(now)), 0.0), else_=UsageTotal.cost_usd)
    rows = db.execute(select(UsageTotal.key, spent).where(UsageTotal.scope == USER))
    return {key: float(value) for key, value in rows}


def user_spent(db: Session, user_id: str, now: datetime | None = None) -> float:
    """What the user has spent in the current period."""
    value = db.execute(
        select(UsageTotal.cost_usd).where(
            UsageTotal.scope == USER,
            UsageTotal.key == user_id,
            not_(_stale(period_start(now))),
        )
    ).scalar_one_or_none()
    return float(value or 0.0)


def _spent(db: Session, scope: str, key: str) -> float:
    value = db.execute(
        select(UsageTotal.cost_usd).where(UsageTotal.scope == scope, UsageTotal.key == key)
    ).scalar_one_or_none()
    return float(value or 0.0)


def deployment_spent(db: Session, period: str) -> float:
    return _spent(db, DEPLOYMENT, period)


def finished(session: WizardSession) -> bool:
    """Whether all four gates are approved, as ``open_sessions`` counts it."""
    gates = session.gate_statuses or {}
    return all(gates.get(key) == "approved" for key in GATE_KEYS)


def session_spent(session: WizardSession) -> float:
    try:
        return float((session.session_metadata or {}).get(SESSION_COST_KEY) or 0.0)
    except (TypeError, ValueError):
        return 0.0


@dataclass(frozen=True)
class _Cap:
    scope: str
    cap: float
    spent: float

    @property
    def left(self) -> float:
        return self.cap - self.spent


def _caps(db: Session, session: WizardSession, now: datetime | None = None) -> list[_Cap]:
    from wizard_api.services import user_tiers

    user_cap, session_cap = user_tiers.caps(db, session.user_id)
    caps = []
    if (cap := session_cap) is not None:
        caps.append(_Cap("session", cap, session_spent(session)))
    if (cap := user_cap) is not None:
        caps.append(_Cap(USER, cap, user_spent(db, session.user_id, now)))
    if (cap := config.deployment_max_cost_usd()) is not None:
        caps.append(_Cap(DEPLOYMENT, cap, _spent(db, DEPLOYMENT, month(now))))
    return caps


def caps_left(db: Session, session: WizardSession, now: datetime | None = None) -> list[_Cap]:
    """The caps that are on, with what each has left; raises UsageCapError for a reached one.

    A cap leaving less than ``MIN_TURN_BUDGET_USD`` counts as reached. The
    deployment's cap is checked first: when it is reached, nobody's message
    goes through, and the user is told so rather than that their own cap is full.
    """
    caps = sorted(_caps(db, session, now), key=lambda c: c.scope != DEPLOYMENT)
    for cap in caps:
        if cap.left < MIN_TURN_BUDGET_USD:
            from wizard_api import audit

            audit.write_account(
                audit.USAGE_CAP_REACHED,
                session,
                audit.Caller("user", audit.owner_or_none(session.user_id)),
                outcome="denied",
                code=cap.scope,
            )
            raise UsageCapError(cap.scope)
    return caps


def check_deployment_cap(db: Session, session: WizardSession, now: datetime | None = None) -> None:
    """Raise UsageCapError when the deployment's cap is reached.

    A turn on the user's own key is held to this cap alone: its agent runs on
    the user's account, but the wizard's own scripts (schema generation) still
    call the deployment's.
    """
    for cap in _caps(db, session, now):
        if cap.scope == DEPLOYMENT and cap.left < MIN_TURN_BUDGET_USD:
            raise UsageCapError(DEPLOYMENT)


def budget_of(caps: list[_Cap], reserved: float = 0.0) -> float | None:
    """The budget ``caps`` leave for a reply; None when no cap is on.

    ``reserved`` is what the user's other running replies were given and have
    not yet been charged for: it is taken off what the user's cap leaves.
    Raises UsageReservedError when that leaves too little while they run: less
    than ``RESERVED_MIN_REPLY_USD``, so the message waits for them instead of
    starting an agent that stops partway. Once they are charged, what is left
    is given, down to ``MIN_TURN_BUDGET_USD``.
    """
    if not caps:
        return None
    lefts = []
    for cap in caps:
        left = cap.left - reserved if cap.scope == USER else cap.left
        if left < MIN_TURN_BUDGET_USD:
            raise UsageReservedError()
        if reserved > 0 and cap.scope == USER and left < RESERVED_MIN_REPLY_USD:
            raise UsageReservedError()
        lefts.append(left)
    return min(lefts)


def chat_budget(
    db: Session, session: WizardSession, now: datetime | None = None, *, reserved: float = 0.0
) -> float | None:
    """What the caps leave for this session's next message; None when no cap is on."""
    return budget_of(caps_left(db, session, now), reserved)


#: Budgets given to replies still running, by user, not yet charged (``reserve``).
#: In the process: one API process holds every live agent.
_RESERVED: dict[str, float] = {}


@dataclass
class Reservation:
    """The budget a reply was given, held against its user's cap until it is charged."""

    user_id: str
    amount: float
    budget: float | None
    released: bool = False

    def release(self) -> None:
        """Give the budget back; the reply's real cost is recorded by then. Safe to repeat."""
        if self.released or not self.amount:
            return
        self.released = True
        left = _RESERVED.get(self.user_id, 0.0) - self.amount
        if left > 1e-9:
            _RESERVED[self.user_id] = left
        else:
            _RESERVED.pop(self.user_id, None)


def reserve(user_id: str, caps: list[_Cap]) -> Reservation:
    """Give a reply its budget and hold it against ``user_id``'s cap.

    Called on the event loop with no await between reading what is held and
    holding more, so two messages at once cannot both get the same money; a
    reply whose agent is still starting is held like a running one. Release it
    once the reply's cost is recorded, or when the message is refused.

    What is held is what the agent may spend: the budget, but no more than
    ``WIZARD_AGENT_MAX_BUDGET_USD``, which the agent gets when it is smaller.
    Holding the whole budget left the user's other sessions almost nothing.
    """
    budget = budget_of(caps, _RESERVED.get(user_id, 0.0))
    amount = budget if budget is not None and any(c.scope == USER for c in caps) else 0.0
    own = config.agent_max_budget_usd()
    if own is not None:
        amount = min(amount, own)
    if amount:
        _RESERVED[user_id] = _RESERVED.get(user_id, 0.0) + amount
    return Reservation(user_id, amount, budget)


def open_sessions(db: Session, user_id: str) -> int:
    """``user_id``'s sessions still in progress: every one with a gate not approved.

    A session is done only when all four gates are approved; one with a gate
    reopened, or approved out of order, still holds its place.
    """
    gates = WizardSession.gate_statuses
    finished = and_(
        *(func.coalesce(gates[key].astext, "pending") == "approved" for key in GATE_KEYS)
    )
    return int(
        db.scalar(
            select(func.count())
            .select_from(WizardSession)
            .where(WizardSession.user_id == user_id, not_(finished))
        )
        or 0
    )


def claim_session(db: Session, user_id: str) -> None:
    """Make room for a new session of ``user_id``, or raise SessionLimitError at the limit.

    The limit counts sessions in progress (``open_sessions``): one with all
    four gates approved is done and holds no place, until a gate of it is
    reopened. The limit is checked here, when a session starts: reopening a
    finished session is not refused, so a user can then have more in progress.
    The user's row is locked first and stays locked, uncommitted, until the
    caller has created the session and committed: a second session started at
    the same moment waits, then counts the first, so two cannot both take the
    last place. On a refusal nothing is left behind; a caller whose creation
    fails rolls back.
    """
    limit = config.max_sessions_per_user()
    statement = insert(UsageTotal).values(scope=USER, key=user_id, sessions_held=1)
    statement = statement.on_conflict_do_update(
        index_elements=[UsageTotal.scope, UsageTotal.key],
        set_={"sessions_held": UsageTotal.sessions_held + 1, "updated_at": func.now()},
    )
    db.execute(statement)
    if limit is not None and open_sessions(db, user_id) >= limit:
        db.rollback()
        raise SessionLimitError(
            f"Your account has {limit} sessions in progress, as many as it may. "
            "Finish one (approve its last gate) or remove one to start a new session."
        )


def release_session(db: Session, user_id: str) -> None:
    """Give back the place of a removed session, in the caller's transaction."""
    db.execute(
        update(UsageTotal)
        .where(
            UsageTotal.scope == USER,
            UsageTotal.key == user_id,
            UsageTotal.sessions_held > 0,
        )
        .values(sessions_held=UsageTotal.sessions_held - 1, updated_at=func.now())
    )


def move_user(db: Session, old_id: str, new_id: str) -> None:
    """Merge ``old_id``'s spend and sessions into ``new_id``, in the caller's transaction.

    For sessions moved to a new owner id (session_service.move_owner): the
    person is the same, so their spend and their places go with them. Spend of
    an earlier period stays behind.
    """
    from wizard_api.services import org_settings

    org_settings.refresh(db)
    start = period_start()
    row = db.execute(
        select(UsageTotal)
        .where(UsageTotal.scope == USER, UsageTotal.key == old_id)
        .with_for_update()
    ).scalar_one_or_none()
    if row is None or old_id == new_id:
        return
    past = start is not None and (row.period_start is None or row.period_start < start)
    statement = insert(UsageTotal).values(
        scope=USER,
        key=new_id,
        cost_usd=0.0 if past else row.cost_usd,
        sessions_held=row.sessions_held,
        warned=row.warned and not past,
        period_start=start if past else row.period_start,
    )
    stale = _stale(start)
    statement = statement.on_conflict_do_update(
        index_elements=[UsageTotal.scope, UsageTotal.key],
        set_={
            "cost_usd": case((stale, 0.0), else_=UsageTotal.cost_usd) + statement.excluded.cost_usd,
            "sessions_held": UsageTotal.sessions_held + statement.excluded.sessions_held,
            "warned": or_(and_(UsageTotal.warned, not_(stale)), statement.excluded.warned),
            "period_start": func.greatest(UsageTotal.period_start, statement.excluded.period_start),
            "updated_at": func.now(),
        },
    )
    db.execute(statement)
    db.delete(row)


def _add(db: Session, scope: str, key: str, cost: float) -> float:
    statement = insert(UsageTotal).values(scope=scope, key=key, cost_usd=cost)
    statement = statement.on_conflict_do_update(
        index_elements=[UsageTotal.scope, UsageTotal.key],
        set_={"cost_usd": UsageTotal.cost_usd + cost, "updated_at": func.now()},
    )
    return float(db.execute(statement.returning(UsageTotal.cost_usd)).scalar_one())


def _add_user(db: Session, user_id: str, cost: float, now: datetime | None) -> float:
    """Add to the user's spend; the first cost of a new period starts it from zero.

    In one statement, so two replies that end at once cannot both start it.
    """
    start = period_start(now)
    stale = _stale(start)
    statement = insert(UsageTotal).values(
        scope=USER, key=user_id, cost_usd=cost, period_start=start
    )
    statement = statement.on_conflict_do_update(
        index_elements=[UsageTotal.scope, UsageTotal.key],
        set_={
            "cost_usd": case((stale, 0.0), else_=UsageTotal.cost_usd) + cost,
            "warned": and_(UsageTotal.warned, not_(stale)),
            "period_start": case((stale, literal(start)), else_=UsageTotal.period_start),
            "updated_at": func.now(),
        },
    )
    return float(db.execute(statement.returning(UsageTotal.cost_usd)).scalar_one())


def _warn_once(db: Session, scope: str, key: str) -> bool:
    """Mark the row warned; True only for the call that did it."""
    marked = db.execute(
        update(UsageTotal)
        .where(UsageTotal.scope == scope, UsageTotal.key == key, UsageTotal.warned.is_(False))
        .values(warned=True)
        .returning(UsageTotal.key)
    ).scalar_one_or_none()
    return marked is not None


def record_cost(
    db: Session,
    user_id: str,
    cost: float,
    *,
    session: WizardSession | None = None,
    now: datetime | None = None,
    warn: bool = True,
) -> list[str]:
    """Add one turn's ``cost`` everywhere it counts; return the scopes to tell the user of.

    ``session`` is None for a session deleted while its turn ran: the user's and
    the deployment's spend still grow. A scope is returned once, the first time
    its spend reaches ``WIZARD_COST_WARN_RATIO`` of its cap. The deployment's is
    logged instead, for whoever runs it. With ``warn`` false (a turn that did
    not complete, so nothing could be said) the spend is counted and no warning
    is marked as given, so the next turn gives it. Nothing is done for a cost
    that is not positive.
    """
    from wizard_api import audit, ops_metrics
    from wizard_api.services import session_service, user_tiers

    if not cost or cost <= 0:
        return []
    user_cap, session_cap = user_tiers.caps(db, user_id)
    ratio = config.cost_warn_ratio()
    notices: list[str] = []
    # Read before the commit, which expires the row: a session deleted meanwhile
    # would fail the read after it.
    spent_in: audit.SessionRef | None = None
    session_total: float | None = None

    if session is not None:
        session_service.lock_fresh(db, session)
        spent_in = audit.ref(session)
        metadata = dict(session.session_metadata or {})
        total = session_spent(session) + cost
        session_total = round(total, 6)
        metadata[SESSION_COST_KEY] = round(total, 6)
        cap = session_cap
        if (
            warn
            and cap is not None
            and total >= ratio * cap
            and not metadata.get(SESSION_WARNED_KEY)
        ):
            metadata[SESSION_WARNED_KEY] = True
            notices.append("session")
        session.session_metadata = metadata

    user_total = _add_user(db, user_id, cost, now)
    cap = user_cap
    if warn and cap is not None and user_total >= ratio * cap and _warn_once(db, USER, user_id):
        notices.append(USER)

    period = month(now)
    deployment_total = _add(db, DEPLOYMENT, period, cost)
    cap = config.deployment_max_cost_usd()
    if cap is not None and deployment_total >= ratio * cap and _warn_once(db, DEPLOYMENT, period):
        logger.warning(
            "the deployment has used %.0f %% of its monthly usage cap (%s)",
            100 * deployment_total / cap,
            period,
        )
        ops_metrics.usage_warnings.add(1, {"scope": DEPLOYMENT})
    db.commit()
    ops_metrics.usage_cost.add(cost)
    # Who spent what. Kept apart from the caps' totals, which an operator can
    # delete to start a user again (README): this record of the spend stays.
    audit.write_account(
        audit.USAGE_COST,
        spent_in,
        audit.Caller("user", audit.owner_or_none(user_id)),
        **{
            "gaik.cost.usd": round(cost, 6),
            "gaik.cost.session_total_usd": session_total,
            "gaik.cost.user_total_usd": round(user_total, 6),
            "gaik.cost.deployment_total_usd": round(deployment_total, 6),
            "gaik.cost.period": period,
        },
    )
    for scope in notices:
        ops_metrics.usage_warnings.add(1, {"scope": scope})
    return notices


def usage_stats(db: Session, now: datetime | None = None) -> dict[str, float]:
    """For the ops gauges: the month's spend, users past the warning share but below
    their cap (near), and users at it (reached)."""
    from wizard_api.services import org_settings, user_tiers

    org_settings.refresh(db)
    stats = {"deployment_spent": _spent(db, DEPLOYMENT, month(now))}
    rows = user_tiers.all_rows(db)
    near = reached = 0
    capped = user_tiers.caps_of(None)[0] is not None
    for key, spent in users_spent(db, now).items():
        cap = user_tiers.caps_of(rows.get(key))[0]
        if cap is None:
            continue
        capped = True
        if spent >= cap - MIN_TURN_BUDGET_USD:
            reached += 1
        elif spent >= cap * config.cost_warn_ratio():
            near += 1
    if capped:
        stats |= {"users_near": float(near), "users_reached": float(reached)}
    return stats


def notice(scope: str, lang: str) -> str:
    """The chat's line for ``scope``, in ``lang`` (fi or en)."""
    texts = NOTICES[scope]
    pct = round(100 * config.cost_warn_ratio())
    return texts.get(lang, texts["en"]).format(pct=pct)

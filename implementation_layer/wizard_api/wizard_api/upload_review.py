"""Operator commands for reviewing uploads the content check refused, run in the api pod.

    python -m wizard_api.upload_review list [--open]
    python -m wizard_api.upload_review show <reference>
    python -m wizard_api.upload_review export <reference> [--out <folder>]
    python -m wizard_api.upload_review allow <reference> --by <name>
    python -m wizard_api.upload_review uphold <reference> --by <name>
    python -m wizard_api.upload_review purge [--apply]

A refusal is recorded without the file (``services/upload_refusals``). When its
owner asks for a review, their note and a copy of the file are kept for at most
14 days in the review folder, which only the api container reads.

``list`` prints one line per refusal (``--open``: appealed and not decided),
with no file name or content; ``kept`` when the kept file is there, ``lost``
when the record names one the folder no longer has (the person can send it
again). ``show`` adds the person's
note. ``export`` copies the kept file for the reviewer to open, named by its
reference and type: into ``exports/`` in the review folder unless ``--out``
names another folder. A copy in ``exports/`` is removed after an hour; remove
one elsewhere when done.

``allow`` records that this owner may upload this exact file (by SHA-256): the
content check is skipped for that owner and file only, and the malware scan
and every other check still run. ``uphold`` keeps it refused. Both remove the
kept copy and record who decided (``--by``, a name or role, at most 64
characters) and when. A later decision replaces an earlier one.

``purge`` lists the kept copies that are due (decided, or appealed over 14 days
ago), files no record keeps, exports older than an hour and records past the
session retention (with their allowances); ``--apply`` removes them. The api
also does this at startup, every hour and on every appeal.

Each command leaves an audit record (``operator.upload_review``): the command, the
reference and whether it succeeded.

These commands work on the ``upload_refusals`` and ``upload_allowances``
tables, as the admin's page does (Settings, Refused files).
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid

from sqlalchemy import select

from wizard_api import audit, telemetry
from wizard_api.db import SessionLocal
from wizard_api.models import UploadRefusal
from wizard_api.models.upload_refusal import DECISION_ALLOWED, DECISION_UPHELD
from wizard_api.services import upload_refusals


def _kept(row: UploadRefusal) -> str:
    """``kept`` when the file is there, ``lost`` when the record names one that is not."""
    if not row.quarantine_path:
        return "-"
    return "kept" if upload_refusals.quarantined_file(row) is not None else "lost"


def _line(row: UploadRefusal) -> str:
    appealed = row.appealed_at.date().isoformat() if row.appealed_at else "-"
    kept = _kept(row)
    return (
        f"{row.id}  {row.created_at.date().isoformat()}  {row.kind:<5} {row.size:>10} B  "
        f"{row.category}/{row.severity} at {row.threshold}  appealed {appealed}  {kept}  "
        f"{row.decision or 'open'}"
    )


def _find(db, reference: str) -> UploadRefusal:
    row = upload_refusals.find(db, reference)
    if row is None:
        sys.exit(f"no refusal {reference}")
    return row


def list_refusals(open_only: bool) -> None:
    with SessionLocal() as db:
        stmt = select(UploadRefusal).order_by(UploadRefusal.created_at)
        if open_only:
            stmt = stmt.where(
                UploadRefusal.appealed_at.is_not(None), UploadRefusal.decision.is_(None)
            )
        rows = list(db.scalars(stmt).all())
        for row in rows:
            print(_line(row))
    print(f"{len(rows)} refusal(s)")


def show(reference: str) -> None:
    with SessionLocal() as db:
        row = _find(db, reference)
        print(_line(row))
        print(f"owner     {row.owner_id}")
        print(f"session   {row.session_id}" + (f"  case {row.case_id}" if row.case_id else ""))
        print(f"sha256    {row.sha256}")
        if row.decision:
            print(f"decided   {row.decision} by {row.decided_by} at {row.decided_at.isoformat()}")
        if row.appeal_note:
            print("note:")
            print(row.appeal_note)


def export(reference: str, out: str | None = None) -> None:
    with SessionLocal() as db:
        row = _find(db, reference)
        source = upload_refusals.quarantined_file(row)
        if source is None:
            if row.quarantine_path:
                sys.exit("the kept file is lost (the review folder was emptied); ask for it again")
            sys.exit("no kept file for this refusal (not appealed, decided, or past 14 days)")
        folder = out or str(upload_refusals.exports_dir())
        os.makedirs(folder, mode=0o700, exist_ok=True)
        target = os.path.join(folder, f"{row.id}.{row.kind}")
        data = upload_refusals.read_copy(row)
        if data is None:
            raise SystemExit("the file is no longer kept")
        with open(target, "wb") as out_file:
            out_file.write(data)
        os.chmod(target, 0o600)
    if out:
        print(f"copied to {target}; remove it when the review is done")
    else:
        print(f"copied to {target}; it is removed after an hour")


def decide(reference: str, decision: str, by: str) -> None:
    if not by.strip():
        sys.exit("--by names who decided")
    with SessionLocal() as db:
        row = _find(db, reference)
        upload_refusals.decide(db, row, decision, by)
    print(f"{reference} {decision}")


def purge(apply: bool) -> None:
    with SessionLocal() as db:
        due = upload_refusals.purge(db, apply=apply)
    for reference in due:
        print(f"{reference}  {'removed' if apply else 'due'}")
    done = "removed" if apply else "due (nothing removed without --apply)"
    records = sum(1 for r in due if r.startswith("record "))
    print(f"{len(due) - records} file(s) and {records} record(s) {done}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="upload_review")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list").add_argument("--open", action="store_true")
    commands.add_parser("show").add_argument("reference")
    export_args = commands.add_parser("export")
    export_args.add_argument("reference")
    export_args.add_argument("--out", default=None)
    for name in ("allow", "uphold"):
        decide_args = commands.add_parser(name)
        decide_args.add_argument("reference")
        decide_args.add_argument("--by", required=True)
    commands.add_parser("purge").add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    # Each command leaves an audit record: which one, and of which refusal; never
    # the file's name or content, the person or what --by says.
    telemetry.setup_for_command()
    fields = {"gaik.operator.command": args.command}
    if hasattr(args, "apply"):
        fields["gaik.operator.apply"] = bool(args.apply)
    if hasattr(args, "reference"):
        fields["gaik.review.id"] = _reference(args.reference)
    outcome = "error"
    try:
        _run(args)
        outcome = "success"
    finally:
        audit.write_account(
            audit.OPERATOR_UPLOAD_REVIEW,
            None,
            audit.Caller("operator"),
            outcome=outcome,
            **fields,
        )
        try:
            telemetry.shutdown()
        except Exception as exc:  # noqa: BLE001 - what the command did stands
            print(f"the record could not be sent: {type(exc).__name__}", file=sys.stderr)


def _reference(typed: str) -> str | None:
    """The refusal's id, or None for something else typed in its place."""
    try:
        return str(uuid.UUID(typed))
    except ValueError:
        return None


def _run(args: argparse.Namespace) -> None:
    if args.command == "list":
        list_refusals(args.open)
    elif args.command == "show":
        show(args.reference)
    elif args.command == "export":
        export(args.reference, args.out)
    elif args.command == "allow":
        decide(args.reference, DECISION_ALLOWED, args.by)
    elif args.command == "uphold":
        decide(args.reference, DECISION_UPHELD, args.by)
    else:
        purge(args.apply)


if __name__ == "__main__":
    main()

"""Operator commands for reviewing uploads the content check refused, run in the api pod.

    python -m wizard_api.upload_review list [--open]
    python -m wizard_api.upload_review show <reference>
    python -m wizard_api.upload_review export <reference> --out <folder>
    python -m wizard_api.upload_review allow <reference> --by <name>
    python -m wizard_api.upload_review uphold <reference> --by <name>
    python -m wizard_api.upload_review purge [--apply]

A refusal is recorded without the file (``services/upload_refusals``). When its
owner asks for a review, their note and a copy of the file are kept for at most
14 days in the review folder, which only the api container reads.

``list`` prints one line per refusal (``--open``: appealed and not decided),
with no file name or content. ``show`` adds the person's note. ``export`` copies
the kept file into ``--out`` for the reviewer to open, named by its reference
and type; remove the copy when done.

``allow`` records that this owner may upload this exact file (by SHA-256): the
content check is skipped for that owner and file only, and the malware scan
and every other check still run. ``uphold`` keeps it refused. Both remove the
kept copy and record who decided (``--by``, a name or role, at most 64
characters) and when. A later decision replaces an earlier one.

``purge`` lists the kept copies that are due (decided, or appealed over 14 days
ago) and files no record keeps; ``--apply`` removes them. The api also does
this at startup and on every appeal.

These commands work on the ``upload_refusals`` and ``upload_allowances``
tables; an admin role in the sign-in service can later replace them with a page
on the same tables.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys

from sqlalchemy import select

from wizard_api.db import SessionLocal
from wizard_api.models import UploadRefusal
from wizard_api.models.upload_refusal import DECISION_ALLOWED, DECISION_UPHELD
from wizard_api.services import upload_refusals


def _line(row: UploadRefusal) -> str:
    appealed = row.appealed_at.date().isoformat() if row.appealed_at else "-"
    kept = "kept" if row.quarantine_path else "-"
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


def export(reference: str, out: str) -> None:
    with SessionLocal() as db:
        row = _find(db, reference)
        source = upload_refusals.quarantined_file(row)
        if source is None:
            sys.exit("no kept file for this refusal (not appealed, decided, or past 14 days)")
        os.makedirs(out, mode=0o700, exist_ok=True)
        target = os.path.join(out, f"{row.id}.{row.kind}")
        shutil.copyfile(source, target)
        os.chmod(target, 0o600)
    print(f"copied to {target}; remove it when the review is done")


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
    print(f"{len(due)} kept file(s) {done}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="upload_review")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list").add_argument("--open", action="store_true")
    commands.add_parser("show").add_argument("reference")
    export_args = commands.add_parser("export")
    export_args.add_argument("reference")
    export_args.add_argument("--out", required=True)
    for name in ("allow", "uphold"):
        decide_args = commands.add_parser(name)
        decide_args.add_argument("reference")
        decide_args.add_argument("--by", required=True)
    commands.add_parser("purge").add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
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

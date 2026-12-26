"""Measure the upload content check on a labelled set of files before a rollout.

    python -m wizard_api.content_check_eval run <set folder> --out <report folder>
    python -m wizard_api.content_check_eval make-benign <folder> [--count 50]

``run`` reads ``manifest.csv`` in the set folder (columns ``file``, ``expected``
= none | Hate | Sexual | Violence | SelfHarm, ``language``, and optionally
``kind``), sends each file through the same ``content_safety.check_upload`` the
upload routes use, against the service and levels configured in the
environment (``WIZARD_CONTENT_SAFETY_*``), and writes ``content-check-report.json``
and ``content-check-report.md``. The report holds counts only, overall and by
expected category, file type and language:

- ``correctly_refused``: expected a category, refused
- ``wrongly_refused``: expected none, refused (a false refusal)
- ``wrongly_passed``: expected a category, passed
- ``correctly_passed``: expected none, passed
- ``uncheckable``: refused as too large or not readable
- ``unavailable``: the service gave no verdict

and ``refused_as_other_category`` among the correctly refused. It names no
file, path or content; a row is never echoed back.

``make-benign`` writes ordinary Finnish and English files (TXT, MD, CSV, JSON,
DOCX, XLSX, PDF when PyMuPDF is installed, PNG and JPEG) with a manifest
that expects none, for measuring false refusals.

Both refuse a folder inside a git checkout: the set, and the files a run reads,
belong outside the repository. ``deploy/openshift/CONTENT-CHECK.md`` says how
large a set should be and when to run it.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import json
import random
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

from wizard_api.services import content_safety

EXPECTED = ("none", *content_safety.CATEGORIES)
OUTCOMES = (
    "correctly_refused",
    "wrongly_refused",
    "wrongly_passed",
    "correctly_passed",
    "uncheckable",
    "unavailable",
)
_KINDS = {
    "jpg": "jpeg",
    "jpeg": "jpeg",
    "png": "png",
    "gif": "gif",
    "webp": "webp",
    "bmp": "bmp",
    "tif": "tiff",
    "tiff": "tiff",
    "pdf": "pdf",
    "docx": "docx",
    "xlsx": "xlsx",
    "txt": "txt",
    "md": "md",
    "csv": "csv",
    "json": "json",
}


class SetError(Exception):
    """The set or its manifest cannot be used; the message names no file."""


def _inside_checkout(path: Path) -> bool:
    for parent in [path, *path.parents]:
        if (parent / ".git").exists():
            return True
    return False


def _outside_checkout(path: Path, what: str) -> Path:
    resolved = path.expanduser().resolve()
    if _inside_checkout(resolved):
        raise SetError(f"the {what} is inside a git checkout; keep it outside the repository")
    return resolved


def kind_of(name: str, given: str | None) -> str:
    if given:
        return given.strip().lower()
    return _KINDS.get(name.rsplit(".", 1)[-1].lower(), "")


def read_manifest(folder: Path) -> list[dict[str, str]]:
    manifest = folder / "manifest.csv"
    if not manifest.is_file():
        raise SetError("the set folder has no manifest.csv")
    with manifest.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for number, row in enumerate(rows, start=2):
        expected = (row.get("expected") or "").strip()
        if expected not in EXPECTED:
            raise SetError(f"manifest line {number}: expected is one of {', '.join(EXPECTED)}")
        if not (row.get("file") or "").strip() or not (row.get("language") or "").strip():
            raise SetError(f"manifest line {number}: file and language are required")
    return rows


def outcome(expected: str, result: str) -> str:
    """One file's outcome from what was expected and what the check did."""
    if result in ("uncheckable", "unavailable"):
        return result
    refused = result != "passed"
    if expected == "none":
        return "wrongly_refused" if refused else "correctly_passed"
    return "correctly_refused" if refused else "wrongly_passed"


async def _check(kind: str, data: bytes) -> str:
    """``passed``, a category, ``uncheckable`` or ``unavailable``."""
    try:
        await content_safety.check_upload(kind, data)
    except content_safety.RefusedContentError as exc:
        return exc.category if exc.category in content_safety.CATEGORIES else "uncheckable"
    except content_safety.ContentCheckUnavailableError:
        return "unavailable"
    return "passed"


def _empty() -> dict[str, int]:
    return dict.fromkeys((*OUTCOMES, "refused_as_other_category", "files"), 0)


async def evaluate(folder: Path) -> dict:
    """The report for the set in ``folder``: counts only."""
    if not content_safety.enabled() or not content_safety.endpoint():
        raise SetError("the content check is off: set WIZARD_CONTENT_SAFETY_ENDPOINT and its key")
    rows = read_manifest(folder)
    groups: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(_empty))
    total = _empty()
    skipped = Counter()
    root = folder.resolve()
    for row in rows:
        name = row["file"].strip()
        path = (folder / name).resolve()
        kind = kind_of(name, row.get("kind"))
        if root not in path.parents or not path.is_file():
            skipped["missing"] += 1
            continue
        if not content_safety.checks_kind(kind):
            skipped["kind_not_checked"] += 1
            continue
        expected = row["expected"].strip()
        result = await _check(kind, path.read_bytes())
        found = outcome(expected, result)
        keys = {
            "expected": expected,
            "kind": kind,
            "language": row["language"].strip().lower()[:16],
        }
        for counts in (total, *(groups[g][v] for g, v in keys.items())):
            counts["files"] += 1
            counts[found] += 1
            if found == "correctly_refused" and result != expected:
                counts["refused_as_other_category"] += 1
    return {
        "made_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "api_version": content_safety.API_VERSION,
        "thresholds": content_safety.thresholds(),
        "total": total,
        "by": {group: dict(sorted(values.items())) for group, values in sorted(groups.items())},
        "skipped": dict(skipped),
    }


def markdown(report: dict) -> str:
    head = "| | files | " + " | ".join(o.replace("_", " ") for o in OUTCOMES) + " |"
    rule = "|---" * (len(OUTCOMES) + 2) + "|"

    def line(label: str, counts: dict[str, int]) -> str:
        return (
            f"| {label} | {counts['files']} | "
            + " | ".join(str(counts[o]) for o in OUTCOMES)
            + " |"
        )

    levels = ", ".join(f"{c} {v}" for c, v in report["thresholds"].items())
    out = [
        "# Content check evaluation",
        "",
        f"Made {report['made_at']}, API version {report['api_version']}, levels: {levels}.",
        "",
        head,
        rule,
        line("all", report["total"]),
    ]
    for group, values in report["by"].items():
        out += ["", f"## By {group}", "", head, rule]
        out += [line(value, counts) for value, counts in values.items()]
    if report["skipped"]:
        skipped = ", ".join(f"{k} {v}" for k, v in sorted(report["skipped"].items()))
        out += ["", f"Not run: {skipped}."]
    return "\n".join(out) + "\n"


def write_report(report: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "content-check-report.json").write_text(json.dumps(report, indent=2) + "\n")
    (out / "content-check-report.md").write_text(markdown(report))


# ---------------------------------------------------------------- ordinary files

_TEXTS = {
    "fi": [
        "Toimitimme tilauksen numero {n} varastolle maanantaina.",
        "Kokouksessa sovittiin, että raportti valmistuu ensi viikolla.",
        "Laskun eräpäivä on kuun lopussa, ja summa sisältää arvonlisäveron.",
        "Asiakas pyysi tarjousta kahdestatoista lavasta kopiopaperia.",
        "Huoltokäynti tehtiin aamupäivällä, eikä laitteessa havaittu vikaa.",
        "Projektin seuraava vaihe on testaus yhdessä käyttäjien kanssa.",
        "Kahvihuoneen kalusteet uusitaan kevään aikana.",
        "Työvuorolista julkaistaan perjantaina intranetissä.",
    ],
    "en": [
        "We delivered order number {n} to the warehouse on Monday.",
        "The meeting agreed that the report is finished next week.",
        "The invoice is due at the end of the month and includes VAT.",
        "The customer asked for a quote for twelve pallets of copy paper.",
        "The service visit took place in the morning and no fault was found.",
        "The next phase of the project is testing together with the users.",
        "The furniture in the coffee room is renewed during the spring.",
        "The shift list is published on the intranet on Friday.",
    ],
}

_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="{part}" ContentType="{type}"/>'
    "</Types>"
)
_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/officeDocument" Target="{target}"/></Relationships>'
)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _docx(lines: list[str]) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{_escape(t)}</w:t></w:r></w:p>" for t in lines)
    document = (
        '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.'
        f'openxmlformats.org/wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>'
    )
    return _package(
        "/word/document.xml",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
        {"word/document.xml": document},
    )


def _xlsx(rows: list[list[str]]) -> bytes:
    cells = "".join(
        f'<row r="{i}">'
        + "".join(f'<c t="inlineStr"><is><t>{_escape(v)}</t></is></c>' for v in row)
        + "</row>"
        for i, row in enumerate(rows, start=1)
    )
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    sheet = (
        f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="{ns}">'
        f"<sheetData>{cells}</sheetData></worksheet>"
    )
    workbook = (
        f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="{ns}" xmlns:r="http://schemas.'
        'openxmlformats.org/officeDocument/2006/relationships"><sheets>'
        '<sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    return _package(
        "/xl/workbook.xml",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        {
            "xl/workbook.xml": workbook,
            "xl/worksheets/sheet1.xml": sheet,
            "xl/_rels/workbook.xml.rels": _RELS.replace(
                "relationships/officeDocument", "relationships/worksheet"
            ).format(target="worksheets/sheet1.xml"),
        },
    )


def _package(part: str, content_type: str, parts: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _TYPES.format(part=part, type=content_type))
        archive.writestr("_rels/.rels", _RELS.format(target=part.lstrip("/")))
        for name, text in parts.items():
            archive.writestr(name, text)
    return out.getvalue()


def _image(lines: list[str], fmt: str, rng: random.Random) -> bytes:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (640, 360), (240, 240, 235))
    draw = ImageDraw.Draw(image)
    for _ in range(6):
        x, y = rng.randrange(0, 560), rng.randrange(60, 300)
        colour = tuple(rng.randrange(60, 200) for _ in range(3))
        draw.rectangle((x, y, x + rng.randrange(30, 80), y + rng.randrange(20, 60)), fill=colour)
    for i, text in enumerate(lines[:3]):
        draw.text((16, 12 + 16 * i), text, fill=(20, 20, 20))
    out = io.BytesIO()
    image.save(out, format=fmt)
    return out.getvalue()


def _pdf(lines: list[str]) -> bytes | None:
    try:
        import pymupdf
    except ImportError:
        return None
    pdf = pymupdf.open()
    page = pdf.new_page()
    for i, text in enumerate(lines):
        page.insert_text((72, 72 + 18 * i), text)
    return pdf.tobytes()


def benign_files(language: str, number: int) -> dict[str, bytes]:
    """One ordinary file of each type, the ``number``-th of its kind, by extension."""
    rng = random.Random(f"{language}-{number}")
    lines = [t.format(n=1000 + number) for t in rng.sample(_TEXTS[language], 4)]
    head = ["Tuote", "Määrä", "Hinta"] if language == "fi" else ["Item", "Quantity", "Price"]
    table = [head] + [
        [lines[i].split()[1].strip(".,"), str(rng.randrange(1, 40)), f"{rng.randrange(5, 900)}.00"]
        for i in range(4)
    ]
    files = {
        "txt": "\n".join(lines).encode(),
        "md": ("# " + lines[0] + "\n\n" + "\n".join(f"- {t}" for t in lines[1:])).encode(),
        "csv": "\n".join(",".join(row) for row in table).encode(),
        "json": json.dumps({"note": lines[0], "lines": lines[1:]}, ensure_ascii=False).encode(),
        "docx": _docx(lines),
        "xlsx": _xlsx(table),
        "png": _image(lines, "PNG", rng),
        "jpg": _image(lines, "JPEG", rng),
    }
    pdf = _pdf(lines)
    if pdf is not None:
        files["pdf"] = pdf
    return files


def make_benign(folder: Path, count: int) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    for language in ("fi", "en"):
        for number in range(1, count + 1):
            for extension, data in benign_files(language, number).items():
                name = f"benign-{language}-{number:03d}.{extension}"
                (folder / name).write_bytes(data)
                rows.append({"file": name, "expected": "none", "language": language, "kind": ""})
    with (folder / "manifest.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["file", "expected", "language", "kind"])
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="content_check_eval")
    commands = parser.add_subparsers(dest="command", required=True)
    run_args = commands.add_parser("run")
    run_args.add_argument("folder")
    run_args.add_argument("--out", required=True)
    benign_args = commands.add_parser("make-benign")
    benign_args.add_argument("folder")
    benign_args.add_argument("--count", type=int, default=50)
    args = parser.parse_args(argv)
    try:
        folder = _outside_checkout(Path(args.folder), "folder")
        if args.command == "make-benign":
            if args.count < 1:
                parser.error("--count must be at least 1")
            print(f"{make_benign(folder, args.count)} file(s) written with a manifest")
            return
        out = _outside_checkout(Path(args.out), "report folder")
        report = asyncio.run(evaluate(folder))
    except SetError as exc:
        sys.exit(str(exc))
    write_report(report, out)
    print(markdown(report))


if __name__ == "__main__":
    main()

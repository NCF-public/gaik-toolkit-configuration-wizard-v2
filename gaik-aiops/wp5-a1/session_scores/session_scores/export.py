"""A wizard session's export (the zip the wizard downloads) as one text a judge can read.

Nothing in the export is run: its files are read as text only, and one that is
too large or in no known text format is named and left out.
"""

from __future__ import annotations

import html
import io
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

TEXT = (
    ".bpmn .csv .html .json .jsonl .log .md .mmd .py .txt .xml .yaml .yml".split()
)  # read as UTF-8; .pdf and .docx have readers of their own
#: The package's files a judge needs besides the outputs: its code and prompts, whatever their
#: names. Its app.py is not among them: the wizard writes the same test page into every package.
PACKAGE_FILE = re.compile(r"files/poc/(?!app\.py$|output/|sample_input/).+\.(md|py)", re.I)
PLAN_FILES = ("files/use_case.blueprint.json", "files/workflow.bpmn")
#: Larger than this unpacked, a file is not opened.
MAX_BYTES = 10_000_000
#: The characters kept of an output, a plan file, a package file and a message.
MAX_OUTPUT, MAX_PLAN, MAX_PACKAGE, MAX_MESSAGE = 12_000, 20_000, 40_000, 3_000
#: The rows and columns read of a workbook's sheet: one cell far away must not cost gigabytes.
MAX_ROWS, MAX_COLUMNS = 20_000, 256
#: The wizard's id for a test run: when it started (UTC) and a few characters.
RUN_ID = re.compile(r"\d{14}-[0-9a-z]{1,8}")


@dataclass(frozen=True)
class Session:
    """An exported session: its text, its last test run and whether that run succeeded."""

    text: str
    last_run: str
    last_run_passed: bool


def _docx(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as docx:
        info = docx.getinfo("word/document.xml")
        if info.file_size > MAX_BYTES:
            return f"[not read: {info.file_size} bytes unpacked]"
        xml = docx.read(info).decode("utf-8", "replace")
    xml = re.sub(r"</w:p>|<w:(br|cr)\b[^>]*>", "\n", xml).replace("<w:tab/>", "\t")
    return html.unescape(re.sub(r"<[^>]+>", "", xml))


def _xlsx(data: bytes) -> str:
    from openpyxl import load_workbook

    with zipfile.ZipFile(io.BytesIO(data)) as book:
        size = sum(info.file_size for info in book.infolist())
    if size > MAX_BYTES:
        return f"[not read: {size} bytes unpacked]"
    # Twice: a formula's saved result, and the formula where the file has no result.
    shown, written = (
        load_workbook(io.BytesIO(data), read_only=True, data_only=only) for only in (True, False)
    )
    lines, length = [], 0
    for sheet in shown.worksheets:
        lines.append(f"[sheet {sheet.title}]")
        cut = (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS
        both = []
        for one in (sheet, written[sheet.title]):
            # The size a file claims for its sheet can be wrong, and would hide cells.
            one.reset_dimensions()
            both.append(one.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLUMNS, values_only=True))
        for row, formulas in zip(*both):
            values = [a if a is not None else b for a, b in zip(row, formulas)]
            while values and values[-1] is None:
                values.pop()
            if values:
                lines.append("\t".join("" if value is None else str(value) for value in values))
                length += len(lines[-1])
            if length > 2 * MAX_OUTPUT:
                return "\n".join(lines)  # more than is kept of an output
        if cut:
            lines.append(f"[only the first {MAX_ROWS} rows and {MAX_COLUMNS} columns were read]")
    return "\n".join(lines)


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)


def as_text(name: str, data: bytes) -> str:
    """A file's text, or a note in brackets that says why there is none."""
    kind = Path(name).suffix.lower()
    try:
        if kind == ".pdf":
            return _pdf(data)
        if kind == ".docx":
            return _docx(data)
        if kind == ".xlsx":
            return _xlsx(data)
    except Exception as error:  # noqa: BLE001 - a broken file is for the judge to see
        return f"[could not be read: {type(error).__name__}]"
    if kind in TEXT:
        return data.decode("utf-8", "replace")
    return f"[not text: {len(data)} bytes]"


def _cut(text: str, limit: int) -> str:
    left = len(text) - limit
    return text if left <= 0 else f"{text[:limit]}\n[{left} more characters left out]"


def read_session(path: Path) -> Session:
    """Read an export. It fails when the session has no test run: there is nothing to judge."""
    with zipfile.ZipFile(path) as export:
        names = [n for n in export.namelist() if not n.endswith("/")]

        def read(name: str, limit: int) -> str:
            size = export.getinfo(name).file_size
            if size > MAX_BYTES:
                return f"[not read: {size} bytes]"
            return _cut(as_text(name, export.read(name)), limit)

        def block(title: str, name: str, limit: int) -> list[str]:
            return [f"\n### {title}", read(name, limit)]

        session = json.loads(export.read("session.json"))
        runs = {n.split("/")[2] for n in names if n.startswith("files/runs/")}
        runs = sorted(run for run in runs if RUN_ID.fullmatch(run))
        if not runs:
            raise ValueError(f"{path.name}: the session has no test run")
        results = {}
        for run in runs:
            name = f"files/runs/{run}/run.json"
            results[run] = json.loads(export.read(name)) if name in names else {}
        last = runs[-1]

        parts = [f"Gates: {json.dumps(session.get('gate_statuses'))}", "\n## Test runs"]
        for run, result in results.items():
            reason = _cut(str(result.get("failure_reason") or "none"), 400)
            parts.append(
                f"- {run}: {result.get('phase')}, exit {result.get('exit_code')}, error: {reason}"
            )
        parts.append(f"\n## Outputs of the last test run ({last})")
        folder = f"files/runs/{last}/"
        for name in names:
            if name.startswith(folder) and name != f"{folder}run.json":
                parts += block(name[len(folder) :], name, MAX_OUTPUT)
        parts.append("\n## The plan and the package")
        listed = [n[len("files/") :] for n in names if n.startswith(("files/poc/", "files/docs/"))]
        shown = {n for n in names if n in PLAN_FILES or PACKAGE_FILE.fullmatch(n)}
        hidden = [n for n in listed if f"files/{n}" not in shown]
        parts.append("Files not shown here: " + (", ".join(hidden) or "none"))
        for name in PLAN_FILES:
            if name in names:
                parts += block(name[len("files/") :], name, MAX_PLAN)
        for name in names:
            if PACKAGE_FILE.fullmatch(name):
                parts += block(name[len("files/") :], name, MAX_PACKAGE)
        parts.append("\n## Conversation")
        for message in (session.get("metadata") or {}).get("messages") or []:
            content = message.get("content")
            if isinstance(content, list):
                content = " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
            parts.append(f"\n**{message.get('role')}**: {_cut(str(content or ''), MAX_MESSAGE)}")
    return Session("\n".join(parts), last, results[last].get("phase") == "succeeded")


def read_inputs(folder: Path) -> dict[str, str]:
    """The files a test case gives the solution, by name."""
    return {
        str(file.relative_to(folder)): _cut(as_text(file.name, file.read_bytes()), MAX_OUTPUT)
        for file in sorted(folder.rglob("*"))
        if file.is_file() and not file.name.startswith(".") and file.stat().st_size <= MAX_BYTES
    }

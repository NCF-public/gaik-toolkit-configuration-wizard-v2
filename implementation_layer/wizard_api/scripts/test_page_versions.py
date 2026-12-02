"""Write wizard_api/services/test_page_versions.py: every test page the wizard has written.

The package check accepts an ``app.py`` or ``ui/index.html`` only if it is a page the
wizard wrote. A package keeps the page it was generated with, so after an upgrade
its page is an earlier version of the template, and that is still the wizard's own.
This lists the SHA-256 of each version of the two templates that shipped in a release
tag (``wizard-v2-*``), and of the current one, with line ends as LF, as the check
compares them. A release that is named in the written file stays in it where its tag
is not there, as in the upstream repository. Work-in-progress commits between releases
are left out: a page from before a later fix is not accepted unless a release carried it.

Run it from the repository root after changing either template, and after each
``wizard-v2-*`` tag, with the release tags fetched, and commit the file it writes. A page
listed as "this branch" is named after the first tag that carries it. One that no fetched
tag carries and that is no longer the current page is not dropped: the script stops and
says so, since packages generated with it would then fail the package check.

    git fetch --tags
    python implementation_layer/wizard_api/scripts/test_page_versions.py

To stop accepting a version (one with a fault that must not run again), delete its
line from the written file, and say why in the commit.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = {
    "app.py": "implementation_layer/solution_wizard/templates/poc/_common/app.py.tmpl",
    "ui/index.html": "implementation_layer/solution_wizard/templates/poc/_common/ui/index.html",
}
OUT = ROOT / "implementation_layer/wizard_api/wizard_api/services/test_page_versions.py"


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True).stdout


def _digest(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


THIS_BRANCH = "this branch"


class UnnamedPageError(RuntimeError):
    """A page listed as "this branch" is in no fetched tag and is not the current page."""


def listed() -> dict[tuple[str, ...], str]:
    """The pages the written file has: a page's SHA-256s -> its release, or
    "this branch" for one not released when the file was written."""
    if not OUT.is_file():
        return {}
    found: dict[tuple[str, ...], str] = {}
    for block in re.split(r"^\s*# ", OUT.read_text(encoding="utf-8"), flags=re.M)[1:]:
        if block.startswith(THIS_BRANCH):
            release = THIS_BRANCH
        else:
            release = block.split(maxsplit=1)[0]
            if not release.startswith("wizard-v2-"):
                continue
        found[tuple(re.findall(r'"([0-9a-f]{64})"', block))] = release
    return found


def releases() -> dict[tuple[str, ...], str]:
    """The page as each release tag and the working tree have it: its files' SHA-256
    in TEMPLATES order -> where it is from. The files are listed together, as a
    release shipped them, so an app.py of one release beside the index.html of
    another is no page the wizard wrote."""
    before = listed()
    found = {page: origin for page, origin in before.items() if origin != THIS_BRANCH}
    tags = _git("tag", "-l", "wizard-v2-*", "--sort=creatordate", "--format=%(refname:short)")
    for tag in tags.decode().split():
        try:
            page = tuple(_digest(_git("show", f"{tag}:{path}")) for path in TEMPLATES.values())
        except subprocess.CalledProcessError:
            continue  # the release had no test page
        found.setdefault(page, tag)
    current = tuple(_digest((ROOT / path).read_bytes()) for path in TEMPLATES.values())
    for page, origin in before.items():
        if origin == THIS_BRANCH and page not in found and page != current:
            # Likely released under a tag this checkout has not fetched: dropping it
            # would refuse the packages generated with it.
            raise UnnamedPageError(
                "a page listed as 'this branch' is in no fetched wizard-v2-* tag and is no "
                "longer the current page. Run 'git fetch --tags' and run this again, so it "
                "is named after its release. If it never shipped, delete its lines from "
                "wizard_api/services/test_page_versions.py first."
            )
    found.setdefault(current, THIS_BRANCH)
    return found


def main() -> None:
    lines = [
        '"""The test pages the wizard has released, by SHA-256 with LF line ends.',
        "",
        "Written by scripts/test_page_versions.py; run it after changing a page template.",
        "A package's app.py and ui/index.html pass the package check when together they",
        "are one of these (poc_service._test_page_problems). The comment is the first",
        'release that carried each page, or "this branch" for a page not released yet.',
        '"""',
        "",
        "TEST_PAGE_FILES: tuple[str, ...] = (",
        *(f'    "{name}",' for name in TEMPLATES),
        ")",
        "",
        "TEST_PAGE_VERSIONS: frozenset[tuple[str, ...]] = frozenset(",
        "    {",
    ]
    for page, origin in releases().items():
        lines.append(f"        # {origin}")
        lines.append("        (")
        lines.extend(f'            "{digest}",' for digest in page)
        lines.append("        ),")
    lines.append("    }")
    lines.append(")")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    try:
        main()
    except UnnamedPageError as exc:
        raise SystemExit(f"test_page_versions: {exc}") from None

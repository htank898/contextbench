"""Turn a folder of Word, Excel and PowerPoint files into Markdown, and say what got lost."""

from __future__ import annotations

import re
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .sources import OFFICE_SUFFIXES, SourceError, list_files

LARGE_TABLE_ROWS = 200
EMPTY_HEADER = re.compile(r"^\|(?:\s*\|)+\n(\|(?: --- \|)+)\n(\|.*\|)$", re.MULTILINE)


@dataclass
class Converted:
    source: str
    output: str
    seconds: float
    characters: int
    headings: list[str]
    warnings: list[str]


def tidy(markdown: str) -> str:
    """Word tables come out with a blank header row. Use the first real row instead."""
    return EMPTY_HEADER.sub(r"\2\n\1", markdown).strip() + "\n"


def losses(path: Path, markdown: str) -> list[str]:
    """Look inside the original for content the Markdown can't hold."""
    out = []
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()

        def count(pattern: str) -> int:
            return sum(bool(re.fullmatch(pattern, name)) for name in names)

        def text_of(pattern: str) -> str:
            return "".join(archive.read(n).decode("utf-8", "replace") for n in names if re.fullmatch(pattern, n))

        if images := count(r"(word|xl|ppt)/media/.*"):
            out.append(f"{images} image(s): any text or data inside them is not in the Markdown")
        if count(r"word/comments\.xml|xl/comments.*\.xml|xl/comments/.*\.xml|ppt/comments/.*\.xml"):
            out.append("comments are dropped")
        if re.search(r"<w:t[ >]", text_of(r"word/(header|footer)\d*\.xml")):
            out.append("page headers and footers are dropped")
        if re.search(r"<w:(ins|del) ", text_of(r"word/document\.xml")):
            out.append("tracked changes: accept or reject them first, then convert again")
        if charts := count(r"(word|xl)/charts/chart\d*\.xml"):
            out.append(f"{charts} chart(s) are dropped (check that the numbers behind them are in a table)")
        if re.search(r'<sheet [^>]*state="(hidden|veryHidden)"', text_of(r"xl/workbook\.xml")):
            out.append("hidden sheets are included, so check they should be shared")
        sheets = text_of(r"xl/worksheets/sheet\d+\.xml")
        if "<f" in sheets:
            out.append("formulas are replaced by their last saved values")
            if re.search(r"</f>\s*(<v\s*/>|<v></v>)?\s*</c>", sheets):
                out.append("some formulas have no saved value and show as NaN: open and save the file in Excel, then convert again")
    rows = longest = 0
    for line in markdown.splitlines():
        rows = rows + 1 if line.startswith("|") else 0
        longest = max(longest, rows)
    if longest > LARGE_TABLE_ROWS:
        out.append(f"a table has about {longest - 2:,} rows: for sums and filters, keep the spreadsheet or a CSV as well")
    if path.suffix.lower() == ".docx" and not re.search(r"^#", markdown, re.MULTILINE):
        out.append("no headings found: use Word's heading styles instead of bold text")
    return out


def convert_folder(source: Path, target: Path) -> list[Converted]:
    try:
        from markitdown import MarkItDown
        from markitdown import MarkItDownException
    except ImportError:
        raise SourceError('converting needs an extra package: install contextbench with its "convert" extra (see the README)') from None

    files = [(rel, p) for rel, p in list_files("convert", source) if p.suffix.lower() in OFFICE_SUFFIXES]
    if not files:
        raise SourceError(f"no .docx, .xlsx or .pptx files in {source}")
    if target.exists() and any(target.iterdir()):
        raise SourceError(f"{target} is not empty. Pick a new folder so nothing gets overwritten")
    converter = MarkItDown(enable_plugins=False)
    results = []
    for rel, path in files:
        started = time.perf_counter()
        try:
            markdown = tidy(converter.convert(str(path)).markdown)
            seconds = time.perf_counter() - started
            warnings = losses(path, markdown)
        except (MarkItDownException, zipfile.BadZipFile) as error:
            raise SourceError(f"could not convert {rel}: {error}") from error
        # Keep the old extension so report.docx and report.xlsx don't collide.
        output = target / f"{rel}.md"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(f"<!-- Converted from {rel} -->\n\n{markdown}", encoding="utf-8")
        headings = [h.strip() for h in re.findall(r"^#{1,3} (.+)$", markdown, re.MULTILINE)]
        results.append(Converted(rel, f"{rel}.md", seconds, len(markdown), headings, warnings))
    lines = ["# Index", "", "Read this first, then open only the files you need.", "",
             "| File | Characters | Sections |", "| --- | --- | --- |"]
    for r in results:
        sections = "; ".join(r.headings[:12]).replace("|", "/") + ("; and more" if len(r.headings) > 12 else "")
        lines.append(f"| {r.output} | {r.characters:,} | {sections} |")
    (target / "INDEX.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return results

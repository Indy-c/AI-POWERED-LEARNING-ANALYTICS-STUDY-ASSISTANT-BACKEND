import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from threading import BoundedSemaphore
from typing import NamedTuple


class PDFExtractionError(Exception):
    """The stored bytes could not be read within the PDF preparation limits."""


class PDFExtractionBusy(Exception):
    """All local PDF preparation slots are occupied."""


_pdf_slots = BoundedSemaphore(2)
_MAX_TEXT_CHARS = 120_000
_TIMEOUT_SECONDS = 20
_STUDY_MAX_PAGES = 300
_STUDY_MAX_TEXT_CHARS = 1_000_000
_STUDY_SECTION_PAGES = 8
_PAGE_COUNTER_SUFFIX = re.compile(r"\s+(?:[|:-]\s*)?page\s+\d+(?:\s+of\s+\d+)?$")
_NUMBERED_HEADING = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){1,3})\.?\s+[^\W\d_]")
_DOT_LEADER = re.compile(r"(?:\.\s*){3,}\d+\s*$")


class _HeadingLine(NamedTuple):
    title: str
    size: float
    top: float
    bottom: float
    bold: bool


class _NumberedHeading(NamedTuple):
    title: str
    number: tuple[int, ...]
    size: float
    bold: bool

# Extract plain text from a PDF file
def extract_pdf_text(file_path: str) -> str:
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError("PDF file was not found")
    
    return extract_pdf_text_from_bytes(path.read_bytes())

# Extract plain text from PDF bytes
def extract_pdf_text_from_bytes(file_bytes: bytes) -> str:
    return _run_pdf_worker(file_bytes).decode("utf-8")


def index_pdf_for_study(file_bytes: bytes) -> dict:
    """Extract numbered pages and inclusive section ranges for guided study."""
    output = _run_pdf_worker(file_bytes, "--study-index")
    try:
        return json.loads(output)
    except ValueError as exc:
        raise PDFExtractionError("Could not read PDF study index") from exc


def _run_pdf_worker(file_bytes: bytes, *args: str) -> bytes:
    if not _pdf_slots.acquire(blocking=False):
        raise PDFExtractionBusy("PDF preparation is busy")

    try:
        # MuPDF runs in a separate process so a slow file can be interrupted.
        result = subprocess.run(
            [sys.executable, __file__, *args],
            input=file_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise PDFExtractionError("PDF preparation timed out") from exc
    finally:
        _pdf_slots.release()

    if result.returncode != 0:
        raise PDFExtractionError("Could not read PDF text")
    return result.stdout


def _extract_in_worker(file_bytes: bytes) -> str:
    import fitz

    parts = []
    remaining = _MAX_TEXT_CHARS
    with fitz.open(stream=file_bytes, filetype="pdf") as pdf:
        if not pdf.is_pdf or pdf.needs_pass:
            raise PDFExtractionError("Expected an unlocked PDF")
        for page in pdf:
            text = page.get_text().replace("\x00", "").strip()
            if text:
                parts.append(text[:remaining])
                remaining -= len(parts[-1]) + 1
            if remaining <= 0:
                break
    return "\n".join(parts).strip()


def _index_in_worker(file_bytes: bytes) -> dict:
    import fitz

    with fitz.open(stream=file_bytes, filetype="pdf") as pdf:
        if not pdf.is_pdf or pdf.needs_pass or pdf.metadata.get("encryption"):
            raise PDFExtractionError("Expected an unlocked PDF")

        page_count = pdf.page_count
        index = {
            "status": "unsupported",
            "reason": None,
            "page_count": page_count,
            "unreadable_pages": [],
            "pages": [],
            "sections": [],
        }
        if page_count > _STUDY_MAX_PAGES:
            index["reason"] = "PDF exceeds the 300-page study limit"
            return index

        starts = _bookmark_starts(pdf, page_count) if page_count > _STUDY_SECTION_PAGES else []
        detect_headings = page_count > _STUDY_SECTION_PAGES and not starts
        page_headings = {}
        numbered_headings = {}
        pages = []
        unreadable = []
        total_chars = 0
        for number, page in enumerate(pdf, start=1):
            text_page = page.get_textpage(flags=fitz.TEXTFLAGS_TEXT)
            text = text_page.extractText().replace("\x00", "").strip()
            total_chars += len(text)
            if total_chars > _STUDY_MAX_TEXT_CHARS:
                index["reason"] = "PDF exceeds the 1,000,000-character study limit"
                return index
            pages.append({"page": number, "text": text})
            if not text:
                unreadable.append(number)
            elif detect_headings:
                page_headings[number], numbered_headings[number] = _page_heading_candidates(text_page)

        if detect_headings:
            starts = _numbered_heading_starts(numbered_headings) or _heading_starts(page_headings)
        index.update(
            status="ready" if total_chars else "no_text",
            reason=None if total_chars else "PDF has no selectable text",
            unreadable_pages=unreadable,
            pages=pages,
            sections=_study_sections(page_count, starts, pages),
        )
        return index


def _bookmark_starts(pdf, page_count: int) -> list[tuple[int, str]]:
    try:
        bookmarks = pdf.get_toc()
    except (RuntimeError, ValueError):
        return []

    starts = {}
    for level, title, page in bookmarks:
        if level == 1 and 1 <= page <= page_count:
            title = " ".join(title.split())[:160].strip()
            if title:
                starts.setdefault(page, title)
    return sorted(starts.items())


def _page_heading_candidates(text_page) -> tuple[list[tuple[str, bool]], list[_NumberedHeading]]:
    from fitz import TEXT_FONT_BOLD

    layout = text_page.extractDICT()
    # The text page was built without images and is reused rather than reparsed.
    lines = sorted(
        (line for block in layout["blocks"] for line in block["lines"]),
        key=lambda line: (line["bbox"][1], line["bbox"][0]),
    )
    samples = []
    for line in lines:
        spans = [span for span in line["spans"] if span["text"].strip()]
        if not spans:
            continue
        title = " ".join("".join(span["text"] for span in line["spans"]).split())
        main_span = max(spans, key=lambda span: len(span["text"]))
        _, top, _, bottom = line["bbox"]
        samples.append(_HeadingLine(
            title, main_span["size"], top, bottom, bool(main_span["flags"] & TEXT_FONT_BOLD),
        ))

    leading = [line for line in samples[:10] if line.top < layout["height"] * 0.85]
    candidates = []
    for offset, (title, size, top, bottom, _) in enumerate(leading[:3]):
        if top > layout["height"] / 3 or not 4 <= len(title) <= 120:
            continue
        if not any(char.isalpha() for char in title):
            continue
        below = [line.size for line in leading[offset + 1:] if line.top >= bottom]
        body_size = median(below) if below else size
        candidates.append((title, size >= max(body_size * 1.3, body_size + 3)))
    return candidates, _numbered_candidates(samples)


def _numbered_candidates(lines: list[_HeadingLine]) -> list[_NumberedHeading]:
    matches = [_NUMBERED_HEADING.match(line.title) for line in lines]
    body_sizes = [line.size for line, match in zip(lines, matches) if not match and len(line.title) >= 10]
    if len(body_sizes) < 2:
        return []

    body_size = median(body_sizes)
    candidates = []
    for offset, (line, match) in enumerate(zip(lines, matches)):
        if not match or len(line.title) > 120 or _DOT_LEADER.search(line.title):
            continue
        if offset and line.top - lines[offset - 1].bottom < body_size * 0.35:
            continue
        if line.size < body_size * 1.12 and not (line.bold and line.size >= body_size):
            continue
        number = tuple(int(part) for part in match[1].split("."))
        candidates.append(_NumberedHeading(line.title, number, line.size, line.bold))
    return candidates


def _numbered_heading_starts(pages: dict[int, list[_NumberedHeading]]) -> list[tuple[int, str]]:
    occurrences = Counter(title for headings in pages.values() for title in {item.title.casefold() for item in headings})
    siblings = defaultdict(list)
    for page, headings in pages.items():
        for heading in headings:
            if occurrences[heading.title.casefold()] == 1:
                siblings[heading.number[:-1]].append((page, heading))

    # A consecutive pair with the same formatting is stronger evidence than a standalone decimal number.
    confirmed = set()
    for group in siblings.values():
        for previous, current in zip(group, group[1:]):
            left, right = previous[1], current[1]
            similar_style = left.bold == right.bold and abs(left.size - right.size) <= max(left.size, right.size) * 0.08
            if right.number[-1] == left.number[-1] + 1 and similar_style:
                confirmed.update((previous, current))

    if not confirmed:
        return []
    depth = min(len(heading.number) for _, heading in confirmed)
    starts = []
    for page, headings in pages.items():
        titles = dict.fromkeys(
            heading.title for heading in headings
            if (page, heading) in confirmed and len(heading.number) == depth
        )
        if titles:
            starts.append((page, "; ".join(titles)))
    # One page of numbered text does not establish a multi-page outline.
    return starts if len(starts) >= 2 else []


def _heading_starts(page_headings: dict[int, list[tuple[str, bool]]]) -> list[tuple[int, str]]:
    def heading_key(title):
        return _PAGE_COUNTER_SUFFIX.sub("", title.casefold())

    occurrences = Counter()
    for candidates in page_headings.values():
        occurrences.update({heading_key(title) for title, _ in candidates})

    starts = []
    for page, candidates in page_headings.items():
        for title, prominent in candidates:
            if prominent and occurrences[heading_key(title)] == 1:
                starts.append((page, title))
                break
    # One display title by itself is not enough evidence of section structure.
    return starts if len(starts) >= 2 else []


def _study_sections(page_count: int, starts: list[tuple[int, str]], pages: list[dict]) -> list[dict]:
    if starts:
        if starts[0][0] > 1:
            starts = [(1, "Front matter"), *starts]
        next_pages = [page for page, _ in starts[1:]] + [page_count + 1]
        sections = []
        for (start, title), next_page in zip(starts, next_pages):
            ranges = []
            chunk_start, chars = start, 0
            for page in pages[start - 1 : next_page - 1]:
                number, size = page["page"], len(page["text"])
                if number > chunk_start and (number - chunk_start >= 24 or chars + size > 56_000):
                    ranges.append((chunk_start, number - 1))
                    chunk_start, chars = number, 0
                chars += size
            ranges.append((chunk_start, next_page - 1))
            for number, (first, last) in enumerate(ranges, start=1):
                suffix = f" (part {number})" if len(ranges) > 1 else ""
                sections.append({
                    "title": title[:160 - len(suffix)].rstrip() + suffix, "start_page": first, "end_page": last,
                })
        return sections

    sections = []
    for start in range(1, page_count + 1, _STUDY_SECTION_PAGES):
        end = min(start + _STUDY_SECTION_PAGES - 1, page_count)
        title = "Whole document" if page_count <= _STUDY_SECTION_PAGES else f"Pages {start}-{end}"
        sections.append({"title": title, "start_page": start, "end_page": end})
    return sections


if __name__ == "__main__":
    try:
        file_bytes = sys.stdin.buffer.read()
        if sys.argv[1:] == ["--study-index"]:
            output = json.dumps(_index_in_worker(file_bytes), ensure_ascii=False)
        else:
            output = _extract_in_worker(file_bytes)
        sys.stdout.buffer.write(output.encode("utf-8"))
    except (PDFExtractionError, RuntimeError, ValueError):
        sys.exit(1)

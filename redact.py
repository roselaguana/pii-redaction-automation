"""Redact sensitive fields from airline expense-reimbursement PDFs.

Handles Delta receipts (web Trip Receipts format, official receipt format,
baggage receipts) and United e-receipts (Gmail-print format). Patterns are
airline-specific and safe to run together — patterns that don't match are
no-ops, so the same script handles both.

Usage:
    python redact.py <input.pdf>

Default naming convention applied:
    - The redacted submission is written to <input.pdf> (the original name).
    - The raw input is preserved at <input>_original.pdf.
    - Auto-trim: United receipts trimmed to pages 1-2; Delta receipts
      trimmed to page 1. (Boilerplate pages aren't useful for expense
      reimbursement.)
    This makes the clean filename the submission file by default, so the
    raw is clearly labeled and never accidentally submitted.

Override:
    python redact.py <input.pdf> <output.pdf>

    With an explicit output, the input is left untouched, no auto-trim is
    applied, and the redacted output goes to the specified path. Useful
    for one-off testing or when you want to keep all pages intact.

Redaction targets:
    Delta — Confirmation/SkyMiles/Ticket label+value lines, flight
            Status/Class/Seat-Cabin values (OPEN, S, CDCP-style codes).
    United — eTicket Itinerary subject-line confirmation, standalone
             Confirmation Number label+value, eTicket number, Seats line
             (plus naked seat assignments on subsequent legs of multi-leg
             itineraries), Frequent Flyer line, Class booking-code line,
             captured codes redacted wherever they appear (footer URLs,
             etc.). When "MileagePlus Accrual Details" appears on a page,
             a full-width block is redacted from that anchor down to the
             next stopping anchor (eTicket Reminders or URL footer) —
             covers the personal mileage table, baggage allowance, and
             Premier-status boilerplate.

Preserved on every receipt:
    Passenger name, payment method, flight info (route, date, flight #),
    full financial breakdown, fare rules, dates, boilerplate text.
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

import fitz  # pymupdf


# ---------------------------------------------------------------------------
# Delta patterns
# ---------------------------------------------------------------------------

# Label+value lines on a single line. The Unicode ligature U+FB01 (`ﬁ`)
# appears in Delta's official receipt format; (?:fi|ﬁ) handles both.
DELTA_LINE_PATTERNS: list[re.Pattern] = [
    re.compile(r"Con(?:fi|ﬁ)rmation Number:\s*[A-Z0-9]+"),
    re.compile(r"Sky[Mm]iles Number:\s*\d+"),
    re.compile(r"Ticket Number:\s*\d+"),
]

# Specific Status/Seat-Cabin values to redact in the flight-info row.
# 'S' (Class) is too generic to search by string; handled positionally below.
DELTA_FLIGHT_INFO_LITERALS = ["OPEN", "CDCP"]


# ---------------------------------------------------------------------------
# United patterns
# ---------------------------------------------------------------------------

# Lines whose entire match (label + value) is redacted.
UNITED_LINE_PATTERNS: list[re.Pattern] = [
    re.compile(r"for Con(?:fi|ﬁ)rmation [A-Z0-9]+"),     # subject + footer
    re.compile(r"eTicket number:\s*\d+"),
    re.compile(r"Seats:\s*[A-Z]+-[A-Z]+\s+\S+"),
    # Naked seat assignment for multi-leg itineraries: subsequent legs'
    # seats appear without a "Seats:" prefix (e.g., "IAH-MEM 08A" alone).
    re.compile(r"\b[A-Z]{3}-[A-Z]{3}\s+\d+[A-Z]+\b"),
    re.compile(r"Frequent Flyer:\s*\S+\s+Premier\s+\w+"),
    re.compile(r"Class:\s*\w+(?:\s+\w+)?\s*\(\w+\)"),
]

# Standalone "Confirmation Number:" label that sits above the value on its
# own line in United's format. The captured code is also redacted via the
# value-capture below, so this catches the label half of that pair.
UNITED_LITERAL_LABELS = ["Confirmation Number:", "Conﬁrmation Number:"]

# Capture sensitive values; group 1 gets redacted wherever it appears in
# the document (catches the standalone code, footer URL references, etc.).
UNITED_VALUE_PATTERNS: list[re.Pattern] = [
    re.compile(r"for Con(?:fi|ﬁ)rmation ([A-Z0-9]+)"),
    re.compile(r"eTicket number:\s*(\d+)"),
]


def _inset(rect: fitz.Rect, margin: float = 1.0) -> fitz.Rect:
    """Shrink rect by `margin` pts on each side. apply_redactions() removes
    any text whose bbox *touches* the redaction rect; on tight layouts a
    raw search_for() rect can clip the line above or the next column over.
    Glyphs occupy less than their bbox, so a 1pt inset still covers the
    value but spares its neighbors. (See Notable Moment #9 in portfolio.)"""
    return fitz.Rect(rect.x0 + margin, rect.y0 + margin,
                     rect.x1 - margin, rect.y1 - margin)


def _detect_airline(doc: fitz.Document) -> str:
    """Identify which airline this receipt is from, by scanning page 1 text.
    Returns 'united', 'delta', or 'unknown'."""
    text = doc[0].get_text()
    if "Receipts@united.com" in text:
        return "united"
    if "Delta Air Lines" in text or "delta.com" in text:
        return "delta"
    return "unknown"


def _trim_pages(doc: fitz.Document, airline: str) -> int:
    """Trim trailing pages per airline workflow. Returns pages removed.

    United Gmail-print receipts are typically 5 pages; pages 3+ are boarding-
    pass / marketing / boilerplate not needed for reimbursement.
    Delta official-format receipts are 3 pages; pages 2-3 are terms-and-
    conditions text. Web Trip-Receipts and baggage receipts are already 1
    page so trim is a no-op.
    """
    original = doc.page_count
    if airline == "united" and doc.page_count > 2:
        doc.delete_pages(list(range(2, doc.page_count)))
    elif airline == "delta" and doc.page_count > 1:
        doc.delete_pages(list(range(1, doc.page_count)))
    return original - doc.page_count


def _redact_delta(page: fitz.Page) -> int:
    """Apply Delta-specific redactions. Returns count of rects added."""
    text = page.get_text()
    count = 0

    # Label+value lines
    for pattern in DELTA_LINE_PATTERNS:
        for match in pattern.finditer(text):
            for rect in page.search_for(match.group(0)):
                page.add_redact_annot(_inset(rect), fill=(0, 0, 0))
                count += 1

    # Flight-info Status/Seat-Cabin values
    for literal in DELTA_FLIGHT_INFO_LITERALS:
        for rect in page.search_for(literal):
            page.add_redact_annot(_inset(rect), fill=(0, 0, 0))
            count += 1

    # The 'S' (Class) value — find it positionally between OPEN and CDCP
    # on the same horizontal line. Search-by-string would over-match.
    open_rects = page.search_for("OPEN")
    cdcp_rects = page.search_for("CDCP")
    if open_rects and cdcp_rects:
        o, c = open_rects[0], cdcp_rects[0]
        for word in page.get_text("words"):
            x0, y0, x1, y1, txt = word[:5]
            if (txt == "S" and abs(y0 - o.y0) < 3
                    and o.x1 < x0 < c.x0):
                page.add_redact_annot(
                    fitz.Rect(x0 + 0.5, y0 + 1, x1 - 0.5, y1 - 1),
                    fill=(0, 0, 0))
                count += 1
                break

    return count


def _redact_united(page: fitz.Page) -> int:
    """Apply United-specific redactions. Returns count of rects added."""
    text = page.get_text()
    count = 0

    # Full-line patterns
    for pattern in UNITED_LINE_PATTERNS:
        for match in pattern.finditer(text):
            for rect in page.search_for(match.group(0)):
                page.add_redact_annot(_inset(rect), fill=(0, 0, 0))
                count += 1

    # Standalone "Confirmation Number:" label
    for label in UNITED_LITERAL_LABELS:
        for rect in page.search_for(label):
            page.add_redact_annot(_inset(rect), fill=(0, 0, 0))
            count += 1

    # Capture values, redact wherever they appear (handles standalone codes,
    # footer URL references, repeated mentions across pages).
    captured: set[str] = set()
    for pattern in UNITED_VALUE_PATTERNS:
        for match in pattern.finditer(text):
            captured.add(match.group(1))
    for value in captured:
        for rect in page.search_for(value):
            page.add_redact_annot(_inset(rect), fill=(0, 0, 0))
            count += 1

    # Block redaction: when "MileagePlus Accrual Details" appears on a page,
    # redact a full-width strip from that anchor down to just above the next
    # stopping anchor (eTicket Reminders or the URL footer, whichever comes
    # first below MileagePlus). This covers the personal mileage accrual
    # table (with name + points), baggage allowance section + Premier-status
    # paragraph, and the "Important Information about MileagePlus Earning"
    # boilerplate. Matches a hand-redaction preference for expense
    # submissions — none of that data is needed for reimbursement.
    mileage_rects = page.search_for("MileagePlus Accrual Details")
    if mileage_rects:
        mileage_y = mileage_rects[0].y0
        # Find bottom anchor: smallest y0 of any stopping anchor that sits
        # below MileagePlus on this page.
        candidates = []
        for anchor in ["eTicket Reminders", "https://mail.google.com"]:
            for r in page.search_for(anchor):
                if r.y0 > mileage_y:
                    candidates.append(r.y0)
        if candidates:
            bottom_y = min(candidates) - 5
            block = fitz.Rect(20, mileage_y - 1,
                              page.rect.width - 20, bottom_y)
            page.add_redact_annot(block, fill=(0, 0, 0))
            count += 1

    return count


def redact_pdf(input_path: Path, output_path: Path,
               *, trim: bool = False) -> dict:
    """Apply combined Delta + United redactions and write to output_path.

    If trim=True, also trims trailing boilerplate pages per airline workflow:
      United → keep pages 1-2; Delta → keep page 1. Trim runs before
      redaction so we don't waste cycles on pages we'll discard.
    """
    doc = fitz.open(input_path)
    airline = _detect_airline(doc)
    pages_trimmed = _trim_pages(doc, airline) if trim else 0

    report = {
        "input": str(input_path),
        "output": str(output_path),
        "airline": airline,
        "pages_trimmed": pages_trimmed,
        "pages": [],
    }

    for page_index, page in enumerate(doc):
        delta_count = _redact_delta(page)
        united_count = _redact_united(page)
        page.apply_redactions()
        report["pages"].append({
            "page": page_index + 1,
            "delta_rects": delta_count,
            "united_rects": united_count,
        })

    doc.save(output_path, deflate=True, garbage=3)
    doc.close()
    return report


def _print_report(report: dict) -> None:
    print(f"  Airline detected: {report['airline']}"
          f" | pages trimmed: {report['pages_trimmed']}")
    for page in report["pages"]:
        total = page["delta_rects"] + page["united_rects"]
        print(f"  Page {page['page']}: {total} rect(s) redacted "
              f"(Delta={page['delta_rects']}, United={page['united_rects']})")


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    input_path = Path(sys.argv[1])
    if not input_path.exists():
        print(f"Error: input file does not exist: {input_path}")
        sys.exit(1)

    if len(sys.argv) >= 3:
        # Explicit output path: leave input alone, write redacted to the
        # specified location. No auto-trim — caller has full control.
        output_path = Path(sys.argv[2])
        report = redact_pdf(input_path, output_path, trim=False)
        print(f"Output: {output_path.name}")
        _print_report(report)
        return

    # Default: apply naming convention.
    # Final state: input.pdf is the redacted submission, input_original.pdf
    # is the raw source.
    original_path = input_path.with_name(f"{input_path.stem}_original.pdf")
    if original_path.exists():
        print(f"Error: {original_path.name} already exists. Move or remove "
              "it first to avoid overwriting an existing original.")
        sys.exit(1)

    # Write redacted to a temp file in the same directory, then rename
    # atomically. Hidden filename (leading dot) keeps it out of the way
    # if anything fails partway.
    tmp_path = input_path.with_name(f".{input_path.stem}.tmp.pdf")
    if tmp_path.exists():
        tmp_path.unlink()

    try:
        report = redact_pdf(input_path, tmp_path, trim=True)
        shutil.move(str(input_path), str(original_path))
        shutil.move(str(tmp_path), str(input_path))
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise

    print(f"Original preserved: {original_path.name}")
    print(f"Redacted submission: {input_path.name}")
    _print_report(report)


if __name__ == "__main__":
    main()

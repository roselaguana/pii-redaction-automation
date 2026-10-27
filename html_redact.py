"""Redact airline receipt EMAILS at the HTML source, before they become PDFs.

redact.py finds sensitive fields by where they sit on a Gmail Print page. A
receipt rendered by a machine has a different layout, so those positions miss
(verified 2026-10-27: a rendered United receipt kept its previous ticket number
and the whole MileagePlus block; a rendered Delta receipt kept everything).

This module works on values instead of positions:
    1. flatten the email to text and collect every sensitive value once
    2. remove each value from the HTML everywhere it appears, links included
    3. blank whole sections that are personal (United's MileagePlus block)
    4. strip every link and image, so nothing rides along in a URL

verify_pdf() is the gate: after rendering, every collected value and a set of
generic shapes (13-digit ticket numbers, loyalty numbers) must be absent from
the PDF's text layer and links. A receipt that fails the gate is never drafted.

Python 3.8 compatible.
"""
from __future__ import annotations

import html as htmllib
import re

MARK = "[redacted]"

# Ticket numbers are 13 digits on every airline.
TICKET_NUMBER = re.compile(r"(?<!\d)\d{13}(?!\d)")

# Values that are sensitive wherever they appear. Group 1 is the value.
VALUE_PATTERNS = [
    re.compile(r"Con(?:fi|ﬁ)rmation(?: Number| #)?:?\s+([A-Z0-9]{6})\b"),
    re.compile(r"\bor (?!TICKET\b)([A-Z0-9]{6}) HAS NO VALUE"),
    re.compile(r"Sky[Mm]iles(?:®)?\s*(?:Number:?|#)\s*(\d{6,12})"),
    re.compile(r"(?:^|\s)#(\d{9,12})\b"),
    re.compile(r"MileagePlus(?:®)?\s*(?:Number:?|#)\s*([A-Z]{0,2}\d{5,12})"),
    re.compile(r"Frequent Flyer:\s*(\S+(?:\s+Premier\s+\w+)?)"),
    re.compile(r"Reference Number:\s*(\d{6,})"),
]

# Shapes that are scrubbed from visible text only (too short to replace inside markup).
TEXT_PATTERNS = [
    # seat on a route: "ORD-LAS 12A" keeps the route, drops the seat
    (re.compile(r"\b([A-Z]{3}-[A-Z]{3})\s+\d{1,2}[A-K]\b"), r"\1 " + MARK),
    # booking class code: "United Economy (W)"
    (re.compile(r"(Class:[^()<]*)\([A-Z]\)"), r"\1(" + MARK + ")"),
    # Delta fare calculation line: its fare basis codes encode the booking class
    (re.compile(r"(Fare Details:).*"), r"\1 " + MARK),
    # loyalty status
    (re.compile(r"\bPremier\s+(?:Silver|Gold|Platinum|1K)\b"), MARK),
    (re.compile(r"\b(?:Silver|Gold|Platinum|Diamond)\s+Medallion\b"), MARK),
]

# Personal sections blanked from the first anchor up to (not including) the second.
BLOCKS = [("MileagePlus Accrual Details", "eTicket Reminders")]

# Shapes that must never survive into a PDF, whatever the source collected.
LEAK_PATTERNS = [
    TICKET_NUMBER,
    re.compile(r"Con(?:fi|ﬁ)rmation(?: Number| #)?:?\s*[A-Z0-9]{6}\b"),
    re.compile(r"Sky[Mm]iles(?:®)?\s*(?:Number:?|#)\s*\d"),
    re.compile(r"Frequent Flyer:\s*(?!\[redacted\])\S"),
    re.compile(r"\b[A-Z]{3}-[A-Z]{3}\s+\d{1,2}[A-K]\b"),
    re.compile(r"Fare Details:\s*(?!\[redacted\])\S"),
    re.compile(r"MileagePlus Accrual Details"),
    re.compile(r"Award Miles"),
]


def flatten(html: str) -> list:
    """Visible text of an email, one string per text node."""
    t = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", html)
    t = re.sub(r"(?s)<!--.*?-->", " ", t)
    t = htmllib.unescape(re.sub(r"<[^>]+>", "\n", t))
    out = []
    for line in t.split("\n"):
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            out.append(line)
    return out


def collect_secrets(lines: list, subject: str = "") -> set:
    """Every sensitive value in a receipt, read from its text."""
    joined = " ".join(lines) + " " + (subject or "")
    found = set(TICKET_NUMBER.findall(joined))
    for pattern in VALUE_PATTERNS:
        for m in pattern.finditer(joined):
            found.add(m.group(1).strip())
    # Delta lists seats in a column under a SEAT header: "DELTA 123" then "14A".
    for i, line in enumerate(lines[:-1]):
        if re.fullmatch(r"DELTA \d{1,4}", line) and re.fullmatch(r"\d{1,2}[A-K]", lines[i + 1]):
            found.add("SEAT:" + lines[i + 1])
    return {v for v in found if v}


def _scrub_text_nodes(html: str, fn) -> str:
    return re.sub(r">([^<]+)<", lambda m: ">" + fn(m.group(1)) + "<", html)


def redact_html(html: str, subject: str = "") -> tuple:
    """Returns (redacted_html, secrets). Secrets feed verify_pdf()."""
    secrets = collect_secrets(flatten(html), subject)
    out = re.sub(r"(?is)<(script|head)\b.*?</\1>", "", html)
    # links and images: drop the attributes so no URL reaches the PDF
    out = re.sub(r"(?is)<img\b[^>]*>", "", out)
    out = re.sub(r"(?is)\s(?:href|src|srcset|background|action)\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", out)
    for anchor, stop in BLOCKS:
        a, b = out.find(anchor), out.find(stop)
        if a != -1 and b > a:
            start = out.rfind(">", 0, a)
            end = out.rfind("<", 0, b)
            out = out[:start] + ">" + MARK + _scrub_text_nodes(out[start:end], lambda s: "")[1:] + out[end:]
    for value in sorted((s for s in secrets if not s.startswith("SEAT:")), key=len, reverse=True):
        out = out.replace(value, MARK)
    seats = {s[5:] for s in secrets if s.startswith("SEAT:")}

    def text_fn(s: str) -> str:
        if s.strip() in seats:
            return s.replace(s.strip(), MARK)
        for pattern, repl in TEXT_PATTERNS:
            s = pattern.sub(repl, s)
        return s

    return _scrub_text_nodes(out, text_fn), secrets


def verify_pdf(pdf_text: str, links: list, secrets: set) -> list:
    """Returns a list of problems. Empty means the PDF is safe to attach."""
    problems = []
    flat = re.sub(r"\s+", "", pdf_text)
    spaced = re.sub(r"\s+", " ", pdf_text)
    for value in secrets:
        v = value[5:] if value.startswith("SEAT:") else value
        if value.startswith("SEAT:"):
            if re.search(r"(?<![\dA-Z])" + re.escape(v) + r"(?![\dA-Z])", spaced):
                problems.append("seat survives")
        elif re.sub(r"\s+", "", v) in flat:
            problems.append("collected value survives (%d chars)" % len(v))
    for pattern in LEAK_PATTERNS:
        if pattern.search(spaced):
            problems.append("leak shape: " + pattern.pattern[:40])
    if links:
        problems.append("%d link(s) in PDF" % len(links))
    return problems

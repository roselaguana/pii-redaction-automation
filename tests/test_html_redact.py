"""Tests for html_redact on synthetic receipts shaped like the real United and Delta emails.

Every value here is invented. Run: python tests/test_html_redact.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import html_redact as H  # noqa: E402

UNITED = """<html><head><style>.x{color:#000}</style></head><body>
<a href="https://www.united.com/manage?pnr=QZ7K2M"><img src="https://img.united.com/logo.png"></a>
<td><b>Confirmation Number:</b></td><td>QZ7K2M</td>
<td>Class: United Economy (W)</td>
<td>eTicket number:</td><td>0162345678901</td>
<td>Seats:</td><td>ORD-LAS 21A</td><td>LAS-SFO 14E</td>
<td>Frequent Flyer:</td><td>UA-XXXXX123 Premier Gold</td>
<td>Total:</td><td>412.30 USD</td>
<td>Remaining value of your previous ticket numbers 0169876543210 was applied to this purchase.</td>
<td>Cancel reservations before the scheduled departure time or TICKET HAS NO VALUE.</td>
<td><b>MileagePlus Accrual Details</b></td><td>Alex Example</td><td>Award Miles</td><td>1234</td>
<td><b>eTicket Reminders</b></td><td>Bags must be checked 45 minutes prior.</td>
</body></html>"""

DELTA = """<html><body>
<td>#9123456789</td><td>SkyMiles</td><td>Member</td>
<td>Confirmation Number</td><td>K4M8RT</td>
<td>Name: EXAMPLE PERSON</td><td>SkyMiles #9123456789</td>
<td>FLIGHT</td><td>SEAT</td><td>DELTA 101</td><td>23A</td><td>DELTA 2202</td><td>8D</td>
<td>Ticket #:</td><td>0067654321098</td><td>$123.45 USD</td>
<td>Fare Details: BOS DL X/ATL DL MSP123.45QAVNA0IL USD123.45END ZP BOSATL</td>
</body></html>"""

failures = 0


def check(name: str, ok: bool) -> None:
    global failures
    print(("PASS " if ok else "FAIL ") + name)
    failures += 0 if ok else 1


def visible(html: str) -> str:
    return " ".join(H.flatten(html))


# United
out, secrets = H.redact_html(UNITED, "eTicket Itinerary and Receipt for Confirmation QZ7K2M")
text = visible(out)
check("united: confirmation code gone everywhere, links included", "QZ7K2M" not in out)
check("united: both ticket numbers gone", "0162345678901" not in out and "0169876543210" not in out)
check("united: seats gone, routes kept", "21A" not in text and "14E" not in text and "ORD-LAS" in text)
check("united: frequent flyer value and status gone", "XXXXX123" not in out and "Premier Gold" not in text)
check("united: booking class code gone, cabin kept", "(W)" not in text and "United Economy" in text)
check("united: mileage block blanked", "Award Miles" not in text and "Alex Example" not in text)
check("united: block stops at eTicket Reminders", "eTicket Reminders" in text)
check("united: the word TICKET is not treated as a code", "TICKET HAS NO VALUE" in text)
check("united: totals kept", "412.30 USD" in text)
check("united: no links or images left", "href" not in out and "<img" not in out)
check("united: gate passes on the redacted text", H.verify_pdf(text, [], secrets) == [])

# Delta
out, secrets = H.redact_html(DELTA, "Your Flight Receipt - EXAMPLE PERSON 25MAY26")
text = visible(out)
check("delta: confirmation code gone", "K4M8RT" not in out)
check("delta: SkyMiles number gone", "9123456789" not in out)
check("delta: ticket number gone", "0067654321098" not in out)
check("delta: seats gone, flight numbers kept", "23A" not in text and "8D" not in text.split() and "DELTA 101" in text)
check("delta: fare line gone, label kept", "QAVNA0IL" not in out and "Fare Details: [redacted]" in text)
check("delta: name and amount kept", "EXAMPLE PERSON" in text and "$123.45 USD" in text)
check("delta: gate passes on the redacted text", H.verify_pdf(text, [], secrets) == [])

# The gate itself
_, secrets = H.redact_html(UNITED, "")
check("gate: unredacted text fails", H.verify_pdf(visible(UNITED), [], secrets) != [])
check("gate: any link fails", H.verify_pdf("clean text", [{"uri": "https://example.com"}], set()) != [])
check("gate: an unredacted fare line fails", H.verify_pdf("Fare Details: BOS DL MSP", [], set()) != [])
check("gate: a stray 13-digit number fails", H.verify_pdf("ref 0161111111111", [], set()) != [])

print(f"\n{failures} failed")
sys.exit(1 if failures else 0)

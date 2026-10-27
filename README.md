# PII Redaction & Ops Automation

A Python tool that classifies expense documents, strips PII using source-specific
rules, verifies redaction programmatically, and automates the downstream submission
step. Built for airline receipts; the pattern applies wherever PII has to cross an
organizational boundary.

---

## The pattern

```
classifier → redactor → verifier → (automate downstream action)
```

1. **Classify** — detect document source from page-1 text (airline, format variant)
2. **Redact** — apply source-specific regex patterns; strip PII by category
3. **Verify** — re-extract text and confirm redacted values are gone (never trust
   visual review alone)
4. **Act** — find the correct email thread, build a draft reply-all with the
   redacted PDF attached; one keystroke to review and send

Surface area: this pattern is applicable wherever PII has to cross an org boundary
— receipts, contracts, HR documents, support tickets, client-facing reports.

---

## Problem

Airline receipts contain booking-system identifiers (confirmation codes, frequent
flyer numbers, eTicket numbers, seat assignments, loyalty status) that have no
business crossing into an employer's expense system. Submitting them raw is a
recurring low-grade security and privacy exposure. Manual redaction is error-prone
and slow; visual inspection misses values that are present in the PDF's text layer
even when they look redacted on screen.

---

## Approach

- Airline auto-detection from page-1 text (United, Delta)
- Per-airline regex patterns covering every PII field in that airline's receipt format
- Positional block redaction for loyalty-program accrual tables (anchored to structural
  markers, not coordinates, so it survives PDF layout variation)
- Programmatic verification: re-extract text after `apply_redactions()` and confirm
  no target value survives
- Auto-trim trailing boilerplate pages per airline format before saving
- Gmail API integration: search for the matching expense thread, build a reply-all
  draft with the redacted PDF attached — draft only, never auto-sends

Key lesson baked into the tool: verify redaction by text extraction, not visual
inspection. A pymupdf `apply_redactions()` over-extension bug was only caught by
re-extracting the text layer after processing; the visual output looked correct.

---

## What shipped

- `redact.py` — classify, redact, verify, rename (default mode) or explicit output
  (override mode)
- `pdf_inspect.py` — diagnostic tool: dump page count, dimensions, and full text
  layer per page
- `gmail_auth.py` — OAuth helper; handles first-run consent flow and token refresh
- `send_reimbursement.py` — single-receipt submission: find thread, build draft
  reply-all, attach redacted PDF
- `send_reimbursement_multi.py` — multi-receipt variant for batch submissions or
  non-standard thread names

In production use across multiple cities since May 2026.

### v0.3: the watcher (October 2026)

The tool above needed a manual step: open the receipt in Gmail, Print, Save as PDF.
Removing that step broke it. A receipt rendered by a machine has a different layout,
and the redaction rules were tied to the Gmail Print layout. Tested on real receipts
before building: a rendered United receipt kept its previous ticket number and the
whole mileage block; a rendered Delta receipt kept everything.

So the watcher redacts the email itself, before it becomes a PDF:

- `html_redact.py` reads each sensitive value once from the email text, removes it
  everywhere it appears (links included), blanks the mileage section, strips every
  link and image, then renders. A value that is gone from the source cannot hide in
  a PDF's text layer.
- `verify_pdf()` is a gate, not a report. Every collected value and a set of generic
  shapes (13-digit ticket numbers, loyalty numbers, seat assignments) must be absent
  from the rendered PDF. A receipt that fails is never drafted.
- `auto_reimburse.py` runs every 15 minutes (launchd). It picks up ticket receipts and
  bag purchases (skipping Wi-Fi and other add-ons), plus bag-receipt PDFs dropped in a
  local folder, matches each to the trip's sign-up thread by city or airport alias,
  and builds or updates one reply-all draft per trip. Then one iMessage: ready, or
  needs you. It never sends email.
- `tests/test_html_redact.py`: synthetic receipts shaped like the real ones.

Personal settings (address, phone, folders, airport aliases) live in `local/`, which
is gitignored. `local.example/config.json` shows the shape.

---

## Stack

Python 3.8+ | pymupdf (`fitz`) | regex | Gmail API (google-api-python-client,
google-auth-oauthlib)

---

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

For Gmail integration, download `credentials.json` from Google Cloud Console
(APIs & Services > Credentials > your OAuth 2.0 client > Download JSON) and
place it in the project root. Update `MY_EMAIL` in `send_reimbursement.py` to
your Gmail address. On first run, `gmail_auth.py` opens a browser for OAuth
consent and writes `token.json` locally.

---

## Usage

```bash
# Redact a receipt (default: rename original, write redacted to clean filename)
python redact.py "receipt.pdf"

# Redact with explicit output path (leaves input untouched)
python redact.py "receipt.pdf" "receipt_redacted.pdf"

# Inspect the text layer of any PDF (pre- or post-redaction)
python pdf_inspect.py "receipt.pdf"

# Find the matching Gmail thread and create a draft reply-all
python send_reimbursement.py "RL travel reimbursement to Austin 2026.pdf"

# Multi-receipt batch (explicit thread ID + city label)
python send_reimbursement_multi.py <thread_id> "Austin" receipt1.pdf receipt2.pdf
```

---

## What is NOT in this repo, and why

**`credentials.json` / `token.json`** — OAuth credentials and access tokens. These
are personal and environment-specific. Instructions for generating your own are in
the Setup section above. They are gitignored and will never appear in this repo's
history.

**`test_data/`** — The only meaningful test for a redaction tool is running it
against real receipts with real PII and verifying the output. Synthetic fixtures
would not catch the ligature handling (`ﬁ` vs `fi`), the positional block anchoring,
or the over-extension edge case that was the hardest bug to find. Real test receipts
are gitignored by design; they stay local.

**`CLAUDE.md`** — Internal project notes used during development with Claude Code.
Contains build history, bug documentation, and context specific to this codebase's
origin. Not needed to use the tool.

**Other airlines** — Delta and United cover the receipts this was built for. The
classify-redact-verify pattern is straightforward to extend: add a new detection
string in `_detect_airline()`, a new pattern list, and a new `_redact_<airline>()`
function following the existing structure.

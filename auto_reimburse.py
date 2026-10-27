"""
auto_reimburse.py

Watches Gmail for airline receipts and a local folder for downloaded bag
receipts. Each one is redacted, checked by a privacy gate, saved, and attached
to ONE draft reply-all in the matching "Housing & Travel for <CITY>" sign-up
thread. Then a single iMessage says what is ready. Never sends email.

    tickets  United "eTicket Itinerary and Receipt", Delta "Your Flight Receipt"
             -> html_redact (redact the HTML, render with headless Chrome, gate)
    bags     United "Thanks for your purchase" whose line items name a bag
             -> same as tickets; other purchases (Wi-Fi, upgrades) are skipped
    folder   PDFs dropped in config "bag_inbox" (e.g. delta.com bag receipts)
             -> redact.py, then the same gate; joins the most recent trip draft

Anything that fails the gate, or has no matching sign-up thread, is not
drafted; the iMessage says "needs you" instead. Unmatched receipts are retried
every run, so adding an airport alias to the config is enough to unstick one.

Usage:
    python auto_reimburse.py                  one polling pass (what launchd runs)
    python auto_reimburse.py --dry-run        do everything except drafts and iMessage
    python auto_reimburse.py --bootstrap      mark current receipts as seen, process nothing
    python auto_reimburse.py --message <id>   process one Gmail message, even if seen

Personal data stays in local/ (gitignored): config.json, state.json, run.log.
See local.example/config.json for the shape.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from email.utils import parsedate_to_datetime
from pathlib import Path

import fitz  # pymupdf

import html_redact
import redact
from gmail_auth import get_service
from send_reimbursement import build_reply_all_recipients, get_latest_message
from send_reimbursement_multi import build_message

PROJECT_DIR = Path(__file__).parent
LOCAL_DIR = PROJECT_DIR / "local"
CONFIG_FILE = LOCAL_DIR / "config.json"
STATE_FILE = LOCAL_DIR / "state.json"
LOG_FILE = LOCAL_DIR / "run.log"

RECEIPT_QUERY = "(from:Receipts@united.com OR from:DeltaAirLines@t.delta.com) newer_than:3d"
THREAD_QUERY = 'subject:("Housing & Travel" OR "Travel & Housing") newer_than:90d'
TRIP_WINDOW_DAYS = 21


# ---------------------------------------------------------------------------
# config, state, log
# ---------------------------------------------------------------------------

def load_config() -> dict:
    if not CONFIG_FILE.exists():
        sys.exit(f"Missing {CONFIG_FILE}. Copy local.example/config.json there and fill it in.")
    cfg = json.loads(CONFIG_FILE.read_text())
    for key in ("output_dir", "bag_inbox"):
        cfg[key] = Path(cfg[key]).expanduser()
    cfg["aliases"] = {k.upper(): v.upper() for k, v in cfg.get("aliases", {}).items()}
    return cfg


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"seen": {}, "trips": {}, "told": {}}


def save_state(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    tmp.replace(STATE_FILE)


def log(line: str) -> None:
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with LOG_FILE.open("a") as f:
        f.write(f"{stamp} {line}\n")
    print(line)


# ---------------------------------------------------------------------------
# reading receipts
# ---------------------------------------------------------------------------

def fetch(service, msg_id: str) -> dict:
    m = service.users().messages().get(userId="me", id=msg_id, format="full").execute()
    headers = {h["name"]: h["value"] for h in m["payload"]["headers"]}
    found = []

    def walk(part):
        if part.get("mimeType") == "text/html" and part["body"].get("data"):
            found.append(base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", "replace"))
        for child in part.get("parts", []) or []:
            walk(child)

    walk(m["payload"])
    return {
        "id": msg_id,
        "from": headers.get("From", ""),
        "subject": headers.get("Subject", ""),
        "date": parsedate_to_datetime(headers["Date"]) if headers.get("Date") else dt.datetime.now(),
        "html": found[0] if found else "",
    }


def classify(msg: dict) -> tuple:
    """Returns (kind, reason). kind is 'ticket', 'bag' or None."""
    sender, subject = msg["from"].lower(), msg["subject"]
    if not msg["html"]:
        return None, "no HTML body"
    if "receipts@united.com" in sender and "eTicket Itinerary and Receipt" in subject:
        return "ticket", "United eTicket"
    if "delta.com" in sender and subject.startswith("Your Flight Receipt"):
        return "ticket", "Delta flight receipt"
    if "receipts@united.com" in sender and "purchase" in subject.lower():
        lines = html_redact.flatten(msg["html"])
        try:
            items = lines[lines.index("Purchase Summary"):lines.index("Total:")]
        except ValueError:
            items = lines
        if any(re.search(r"(?i)\bbag", line) for line in items):
            return "bag", "United bag purchase"
        return None, "United purchase, not a bag"
    return None, "not a receipt"


def receipt_places(lines: list, aliases: dict) -> list:
    """Upper-case place names a receipt mentions: printed city names plus aliased airport codes."""
    joined = " ".join(lines)
    codes = set(re.findall(r"\b([A-Z]{3})-([A-Z]{3})\b", joined))
    codes = {c for pair in codes for c in pair} | set(re.findall(r"\(([A-Z]{3})\)", joined))
    names = {m.upper() for m in re.findall(r"([A-Za-z .'-]+), [A-Z]{2}, US \([A-Z]{3}\)", joined)}
    names = {n.strip() for n in names}
    return sorted(names | {aliases[c] for c in codes if c in aliases})


def find_thread(service, places: list):
    """Most recent sign-up thread whose subject names one of the places. Returns (thread_id, place) or (None, None)."""
    resp = service.users().threads().list(userId="me", q=THREAD_QUERY, maxResults=30).execute()
    for t in resp.get("threads", []):
        th = service.users().threads().get(userId="me", id=t["id"], format="metadata",
                                           metadataHeaders=["Subject"]).execute()
        subject = next((h["value"] for h in th["messages"][0]["payload"]["headers"] if h["name"] == "Subject"), "")
        for place in places:
            if re.search(r"(?<![A-Z])" + re.escape(place) + r"(?![A-Z])", subject.upper()):
                return t["id"], place
    return None, None


# ---------------------------------------------------------------------------
# making safe PDFs
# ---------------------------------------------------------------------------

def render(html: str, out_path: Path, chrome: str) -> None:
    with tempfile.TemporaryDirectory() as work:
        page = Path(work) / "receipt.html"
        page.write_text('<meta charset="utf-8">' + html)
        subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--user-data-dir={work}/profile", f"--print-to-pdf={out_path}", page.as_uri()],
                       check=True, capture_output=True, timeout=120)


def trim_and_check(pdf_path: Path, secrets: set) -> list:
    """Drop trailing boilerplate pages (after the last page with money on it), then run the gate."""
    doc = fitz.open(pdf_path)
    money = [i for i, p in enumerate(doc) if re.search(r"USD|\$\d", p.get_text())]
    if money and money[-1] < doc.page_count - 1:
        doc.delete_pages(list(range(money[-1] + 1, doc.page_count)))
        tmp = pdf_path.with_name("." + pdf_path.name)
        doc.save(tmp, deflate=True, garbage=3)
        doc.close()
        tmp.replace(pdf_path)
        doc = fitz.open(pdf_path)
    text = "\n".join(p.get_text() for p in doc)
    links = [link for p in doc for link in p.get_links()]
    doc.close()
    return html_redact.verify_pdf(text, links, secrets)


def safe_email_pdf(msg: dict, out_path: Path, chrome: str) -> list:
    clean, secrets = html_redact.redact_html(msg["html"], msg["subject"])
    if not secrets:
        return ["no sensitive values found; unknown layout, not trusted"]
    render(clean, out_path, chrome)
    return trim_and_check(out_path, secrets)


def safe_folder_pdf(src: Path, out_path: Path) -> list:
    raw = fitz.open(src)
    lines = [l for p in raw for l in p.get_text().split("\n") if l.strip()]
    raw.close()
    secrets = html_redact.collect_secrets(lines)
    if not secrets:
        return ["no sensitive values found; unknown layout, not trusted"]
    with tempfile.TemporaryDirectory() as work:
        tmp = Path(work) / "redacted.pdf"
        redact.redact_pdf(src, tmp, trim=True)
        doc = fitz.open(tmp)
        for page in doc:
            for link in page.get_links():
                page.delete_link(link)
        doc.save(out_path, deflate=True, garbage=3)
        doc.close()
    return trim_and_check(out_path, secrets)


def free_name(folder: Path, stem: str) -> Path:
    path, n = folder / f"{stem}.pdf", 2
    while path.exists():
        path, n = folder / f"{stem} ({n}).pdf", n + 1
    return path


# ---------------------------------------------------------------------------
# drafts and messages
# ---------------------------------------------------------------------------

def upsert_draft(service, cfg: dict, trip: dict, thread_id: str) -> None:
    """Create the trip's draft, or replace it with one carrying every file so far.
    If the old draft is gone (sent or deleted), start a new one with only the files not yet sent."""
    files = [Path(f) for f in trip["files"]]
    if trip.get("draft_id"):
        try:
            service.users().drafts().get(userId="me", id=trip["draft_id"], format="minimal").execute()
        except Exception:
            trip["draft_id"] = None
            files = [Path(f) for f in trip["files"] if f not in trip.get("drafted", [])]
            trip["files"] = [str(f) for f in files]
    latest = get_latest_message(service, thread_id)
    headers = {h["name"].lower(): h["value"] for h in latest["payload"]["headers"]}
    subject = headers.get("subject", "")
    subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    to, cc = build_reply_all_recipients(latest, cfg["my_email"])
    kinds = sorted({"baggage" if "baggage" in f.name else "travel" for f in files}, reverse=True)
    body = f"{cfg.get('greeting', 'Hello!')} I'm submitting my {' and '.join(kinds)} reimbursement for {trip['city']}. Thank you!"
    mime = build_message(to, cc, subject, body, headers.get("message-id", ""), headers.get("references", ""), files)
    mime.replace_header("From", cfg["my_email"])
    payload = {"message": {"raw": base64.urlsafe_b64encode(bytes(mime)).decode(), "threadId": thread_id}}
    if trip.get("draft_id"):
        service.users().drafts().update(userId="me", id=trip["draft_id"], body=payload).execute()
    else:
        trip["draft_id"] = service.users().drafts().create(userId="me", body=payload).execute()["id"]
    trip["drafted"] = [str(f) for f in files]


def imessage(cfg: dict, text: str, dry: bool) -> None:
    if dry:
        print("[dry-run iMessage]", text)
        return
    script = ['-e', 'on run argv',
              '-e', 'tell application "Messages" to send (item 1 of argv) to participant (item 2 of argv) '
                    'of (1st account whose service type = iMessage)',
              '-e', 'end run']
    subprocess.run(["osascript"] + script + [text, cfg["imessage_to"]], check=True, capture_output=True, timeout=60)


# ---------------------------------------------------------------------------
# one pass
# ---------------------------------------------------------------------------

def run(args: list) -> None:
    dry = "--dry-run" in args
    cfg, state = load_config(), load_state()
    if dry:
        cfg["output_dir"] = LOCAL_DIR / "dry-run"
        cfg["output_dir"].mkdir(exist_ok=True)
    service = get_service()
    chrome = cfg.get("chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    ready, needs = {}, []

    if "--message" in args:
        ids = [args[args.index("--message") + 1]]
    else:
        resp = service.users().messages().list(userId="me", q=RECEIPT_QUERY, maxResults=20).execute()
        ids = [m["id"] for m in resp.get("messages", [])]
        ids = [i for i in ids if state["seen"].get(i) in (None, "waiting")]
    if "--bootstrap" in args:
        for i in ids:
            state["seen"][i] = "bootstrap"
        save_state(state)
        log(f"bootstrap: marked {len(ids)} receipt(s) seen")
        return

    for msg_id in ids:
        msg = fetch(service, msg_id)
        kind, reason = classify(msg)
        if not kind:
            state["seen"][msg_id] = "skipped: " + reason
            log(f"{msg_id} skipped ({reason})")
            continue
        places = receipt_places(html_redact.flatten(msg["html"]), cfg["aliases"])
        thread_id, place = find_thread(service, places)
        if not thread_id:
            state["seen"][msg_id] = "waiting"
            if not state["told"].get(msg_id):
                needs.append(f"{reason} ({msg['date']:%b %-d}) matches no sign-up thread. Places seen: "
                             f"{', '.join(places) or 'none'}. Ignore if personal, or add an alias.")
                state["told"][msg_id] = "no thread"
            log(f"{msg_id} {kind} waiting: no thread for {places}")
            continue
        city = place.title()
        stem = f"{cfg.get('file_prefix', 'RL')} {'travel' if kind == 'ticket' else 'baggage'} reimbursement to {city} {msg['date']:%Y}"
        out = free_name(cfg["output_dir"], stem)
        problems = safe_email_pdf(msg, out, chrome)
        if problems:
            if out.exists():
                out.unlink()
            state["seen"][msg_id] = "failed gate"
            needs.append(f"{reason} for {city} failed the privacy check. Nothing drafted; use rad by hand.")
            log(f"{msg_id} FAILED gate: {problems}")
            continue
        trip = state["trips"].setdefault(thread_id, {"city": city, "files": []})
        trip["files"].append(str(out))
        trip["updated"] = dt.datetime.now().isoformat()
        ready.setdefault(thread_id, []).append(out.name)
        state["seen"][msg_id] = "done"
        log(f"{msg_id} {kind} ok -> {out.name}")

    inbox = cfg["bag_inbox"]
    inbox.mkdir(parents=True, exist_ok=True)
    for src in sorted(p for p in inbox.glob("*.pdf") if not p.name.startswith(".")):
        cutoff = (dt.datetime.now() - dt.timedelta(days=TRIP_WINDOW_DAYS)).isoformat()
        recent = sorted(((t.get("updated", ""), tid) for tid, t in state["trips"].items() if t.get("updated", "") >= cutoff), reverse=True)
        if not recent:
            if not state["told"].get(src.name):
                needs.append(f"Bag receipt {src.name} is in the inbox but no trip in the last {TRIP_WINDOW_DAYS} days.")
                state["told"][src.name] = "no trip"
            continue
        thread_id = recent[0][1]
        trip = state["trips"][thread_id]
        out = free_name(cfg["output_dir"], f"{cfg.get('file_prefix', 'RL')} baggage reimbursement to {trip['city']} {dt.date.today():%Y}")
        problems = safe_folder_pdf(src, out)
        if problems:
            if out.exists():
                out.unlink()
            if not state["told"].get(src.name):
                needs.append(f"Bag receipt {src.name} failed the privacy check. Left in the inbox.")
                state["told"][src.name] = "failed gate"
            log(f"folder {src.name} FAILED gate: {problems}")
            continue
        if not dry:
            shutil.move(str(src), str(out.with_name(out.stem + "_original.pdf")))
        trip["files"].append(str(out))
        trip["updated"] = dt.datetime.now().isoformat()
        ready.setdefault(thread_id, []).append(out.name)
        log(f"folder {src.name} ok -> {out.name}")

    for thread_id in ready:
        if dry:
            log(f"dry-run: would draft {state['trips'][thread_id]['files']} into {thread_id}")
            continue
        upsert_draft(service, cfg, state["trips"][thread_id], thread_id)
        log(f"draft {state['trips'][thread_id]['draft_id']} in thread {thread_id}")

    lines = []
    for thread_id, names in ready.items():
        trip = state["trips"][thread_id]
        lines.append(f"Reimbursement draft ready: {trip['city']}, {len(trip['files'])} PDF(s), added {', '.join(names)}. "
                     f"Review and send: https://mail.google.com/mail/u/0/#all/{thread_id}")
    lines += ["Needs you: " + n for n in needs]
    if lines:
        imessage(cfg, "\n\n".join(lines), dry)
    if not dry:
        save_state(state)


def main() -> None:
    LOCAL_DIR.mkdir(exist_ok=True)
    try:
        run(sys.argv[1:])
    except Exception as exc:
        log("ERROR " + "".join(traceback.format_exception_only(type(exc), exc)).strip())
        state = load_state() if STATE_FILE.exists() else {"seen": {}, "trips": {}, "told": {}}
        key = f"error:{type(exc).__name__}:{dt.date.today()}"
        if not state["told"].get(key) and "--dry-run" not in sys.argv:
            state["told"][key] = "told"
            save_state(state)
            hint = " The Gmail login may have expired: run gmail_auth.py." if "auth" in repr(exc).lower() or "Refresh" in type(exc).__name__ else ""
            try:
                imessage(load_config(), f"Reimbursement watcher hit an error ({type(exc).__name__}).{hint} Log: local/run.log", False)
            except Exception:
                pass
        sys.exit(1)


if __name__ == "__main__":
    main()

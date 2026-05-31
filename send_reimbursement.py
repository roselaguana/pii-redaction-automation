"""
send_reimbursement.py

Takes a redacted travel-reimbursement PDF, finds the matching
"Travel & Housing for [CITY]" thread in Gmail, and creates a
DRAFT reply-all to the latest message in that thread with the
PDF attached. Does not auto-send — the user reviews and clicks Send.

Usage:
    python send_reimbursement.py <path-to-redacted.pdf>

Filename convention required:
    RL travel reimbursement to <City> <YYYY>.pdf
"""

from __future__ import annotations

import base64
import mimetypes
import re
import sys
from email.message import EmailMessage
from email.utils import formataddr, getaddresses
from pathlib import Path

from gmail_auth import get_service

MY_EMAIL = "your.email@gmail.com"  # Replace with your Gmail address

FILENAME_PATTERN = re.compile(
    r"RL travel reimbursement to (.+?)(?:\s+\d{4})?\.pdf$",
    re.IGNORECASE,
)


def extract_city(pdf_path: Path) -> str:
    m = FILENAME_PATTERN.match(pdf_path.name)
    if not m:
        raise ValueError(
            f"Filename does not match 'RL travel reimbursement to <City> <YYYY>.pdf': "
            f"{pdf_path.name}"
        )
    return m.group(1).strip()


def find_housing_thread(service, city_upper: str):
    query = f'subject:"Travel & Housing for {city_upper}"'
    result = service.users().threads().list(
        userId="me", q=query, maxResults=5
    ).execute()
    threads = result.get("threads", [])
    if not threads:
        raise RuntimeError(
            f"No thread found for query: {query}\n"
            f"Check the subject line in Gmail — is it exactly "
            f"'Travel & Housing for {city_upper}'?"
        )
    return threads[0]


def get_latest_message(service, thread_id: str):
    thread = service.users().threads().get(
        userId="me",
        id=thread_id,
        format="metadata",
        metadataHeaders=["From", "To", "Cc", "Subject", "Message-ID", "References"],
    ).execute()
    messages = thread.get("messages", [])
    if not messages:
        raise RuntimeError(f"Thread {thread_id} has no messages")
    return messages[-1]


def parse_addresses(header_value: str) -> list[str]:
    if not header_value:
        return []
    parsed = getaddresses([header_value])
    out = []
    for name, email in parsed:
        if not email:
            continue
        out.append(formataddr((name, email)) if name else email)
    return out


def build_reply_all_recipients(latest_msg, me: str) -> tuple[list[str], list[str]]:
    headers = {h["name"].lower(): h["value"] for h in latest_msg["payload"]["headers"]}
    orig_from = parse_addresses(headers.get("from", ""))
    orig_to = parse_addresses(headers.get("to", ""))
    orig_cc = parse_addresses(headers.get("cc", ""))

    def is_me(addr: str) -> bool:
        return me.lower() in addr.lower()

    seen: set[str] = set()

    def add(addr: str, bucket: list[str]):
        if is_me(addr):
            return
        _, email = getaddresses([addr])[0]
        key = email.lower()
        if not key or key in seen:
            return
        seen.add(key)
        bucket.append(addr)

    to: list[str] = []
    for a in orig_from:
        add(a, to)
    for a in orig_to:
        add(a, to)

    cc: list[str] = []
    for a in orig_cc:
        add(a, cc)

    return to, cc


def build_message(
    to: list[str],
    cc: list[str],
    subject: str,
    body: str,
    in_reply_to: str,
    references: str,
    attachment: Path,
) -> EmailMessage:
    msg = EmailMessage()
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["From"] = MY_EMAIL
    msg["Subject"] = subject
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        refs = (references + " " if references else "") + in_reply_to
        msg["References"] = refs.strip()
    msg.set_content(body)

    ctype, _ = mimetypes.guess_type(str(attachment))
    if ctype is None:
        ctype = "application/pdf"
    maintype, subtype = ctype.split("/", 1)
    msg.add_attachment(
        attachment.read_bytes(),
        maintype=maintype,
        subtype=subtype,
        filename=attachment.name,
    )
    return msg


def main():
    if len(sys.argv) != 2:
        print(
            "Usage: python send_reimbursement.py <path-to-redacted.pdf>",
            file=sys.stderr,
        )
        sys.exit(1)

    pdf_path = Path(sys.argv[1]).expanduser().resolve()
    if not pdf_path.exists():
        print(f"File not found: {pdf_path}", file=sys.stderr)
        sys.exit(1)

    city_raw = extract_city(pdf_path)
    city_upper = city_raw.upper()
    city_pretty = city_raw.title()
    print(f"City: {city_pretty} (search: {city_upper})")

    service = get_service()
    print(f"Searching Gmail for 'Travel & Housing for {city_upper}' thread...")
    thread = find_housing_thread(service, city_upper)
    thread_id = thread["id"]
    print(f"  Found thread id: {thread_id}")

    latest = get_latest_message(service, thread_id)
    headers = {h["name"].lower(): h["value"] for h in latest["payload"]["headers"]}

    orig_subject = headers.get("subject", f"Travel & Housing for {city_upper}")
    subject = orig_subject if orig_subject.lower().startswith("re:") else f"Re: {orig_subject}"

    to, cc = build_reply_all_recipients(latest, MY_EMAIL)
    body = f"Hello! I'm submitting my travel reimbursement for {city_pretty}! Thank you"

    msg_id = headers.get("message-id", "")
    references = headers.get("references", "")

    msg = build_message(to, cc, subject, body, msg_id, references, pdf_path)

    print()
    print("--- Draft preview ---")
    print(f"To:      {', '.join(to) if to else '(none)'}")
    print(f"Cc:      {', '.join(cc) if cc else '(none)'}")
    print(f"Subject: {subject}")
    print(f"Body:    {body}")
    print(f"Attach:  {pdf_path.name}")
    print("---------------------")
    print()

    raw = base64.urlsafe_b64encode(bytes(msg)).decode()
    draft_body = {"message": {"raw": raw, "threadId": thread_id}}
    draft = service.users().drafts().create(userId="me", body=draft_body).execute()

    print(f"Draft created. ID: {draft['id']}")
    print("Open Gmail → Drafts (or the original thread) to review and send.")


if __name__ == "__main__":
    main()

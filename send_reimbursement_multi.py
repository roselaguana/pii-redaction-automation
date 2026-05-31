"""
send_reimbursement_multi.py

Multi-attachment variant of send_reimbursement.py for batches that don't
fit the single-file / "Travel & Housing for <City>" convention — e.g. a
split-week thread named differently, or a submission that bundles a flight
receipt plus separate baggage receipts.

Creates ONE draft reply-all to the latest message of an explicit thread,
with every provided PDF attached. Draft only — never auto-sends.

Usage:
    python send_reimbursement_multi.py <thread_id> "<City>" <pdf1> [<pdf2> ...]
"""

from __future__ import annotations

import base64
import mimetypes
import sys
from email.message import EmailMessage
from pathlib import Path

from gmail_auth import get_service
from send_reimbursement import (
    MY_EMAIL,
    build_reply_all_recipients,
    get_latest_message,
)


def build_message(to, cc, subject, body, in_reply_to, references, attachments):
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

    for attachment in attachments:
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
    if len(sys.argv) < 4:
        print(
            'Usage: python send_reimbursement_multi.py '
            '<thread_id> "<City>" <pdf1> [<pdf2> ...]',
            file=sys.stderr,
        )
        sys.exit(1)

    thread_id = sys.argv[1]
    city_pretty = sys.argv[2]
    pdf_paths = []
    for arg in sys.argv[3:]:
        p = Path(arg).expanduser().resolve()
        if not p.exists():
            print(f"File not found: {p}", file=sys.stderr)
            sys.exit(1)
        pdf_paths.append(p)

    service = get_service()
    latest = get_latest_message(service, thread_id)
    headers = {h["name"].lower(): h["value"] for h in latest["payload"]["headers"]}

    orig_subject = headers.get("subject", "")
    subject = orig_subject if orig_subject.lower().startswith("re:") else f"Re: {orig_subject}"

    to, cc = build_reply_all_recipients(latest, MY_EMAIL)
    body = (
        f"Hello! I'm submitting my travel and baggage reimbursements for "
        f"{city_pretty}! Thank you"
    )

    msg_id = headers.get("message-id", "")
    references = headers.get("references", "")

    msg = build_message(to, cc, subject, body, msg_id, references, pdf_paths)

    print("--- Draft preview ---")
    print(f"Thread:  {thread_id}")
    print(f"To:      {', '.join(to) if to else '(none)'}")
    print(f"Cc:      {', '.join(cc) if cc else '(none)'}")
    print(f"Subject: {subject}")
    print(f"Body:    {body}")
    print("Attach:")
    for p in pdf_paths:
        print(f"   - {p.name}")
    print("---------------------")

    raw = base64.urlsafe_b64encode(bytes(msg)).decode()
    draft_body = {"message": {"raw": raw, "threadId": thread_id}}
    draft = service.users().drafts().create(userId="me", body=draft_body).execute()

    print(f"Draft created. ID: {draft['id']}")
    print("Open Gmail → the thread to review and send.")


if __name__ == "__main__":
    main()

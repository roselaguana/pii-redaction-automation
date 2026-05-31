"""
Gmail OAuth helper.

Reads credentials.json (downloaded from Google Cloud Console),
runs the user-consent flow on first run, saves token.json,
auto-refreshes the token on subsequent runs.

Run directly to do a smoke test:
    python gmail_auth.py
"""

from __future__ import annotations

from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

# compose: create/update/delete drafts, send messages.
# readonly: search inbox + read message metadata/headers to find the
# Travel & Housing thread and gather reply-all recipients.
SCOPES = [
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.readonly",
]

PROJECT_DIR = Path(__file__).parent
CREDENTIALS_FILE = PROJECT_DIR / "credentials.json"
TOKEN_FILE = PROJECT_DIR / "token.json"


def get_service():
    """Return an authenticated Gmail API service object."""
    creds = None

    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CREDENTIALS_FILE.exists():
                raise FileNotFoundError(
                    f"Missing {CREDENTIALS_FILE}.\n"
                    "Download it from Google Cloud Console: "
                    "APIs & Services -> Credentials -> your OAuth client -> "
                    "Download JSON, then move it to this folder."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
            creds = flow.run_local_server(port=0)

        TOKEN_FILE.write_text(creds.to_json())

    return build("gmail", "v1", credentials=creds)


if __name__ == "__main__":
    service = get_service()
    profile = service.users().getProfile(userId="me").execute()
    print(f"Auth OK. Connected as {profile['emailAddress']}")
    print(f"Total messages in account: {profile['messagesTotal']:,}")

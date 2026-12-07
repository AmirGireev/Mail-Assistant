import email
import imaplib
import re
import ssl
from contextlib import contextmanager
from datetime import datetime, timezone
from email import policy
from email.utils import getaddresses, parsedate_to_datetime

from bs4 import BeautifulSoup

import crypto


# mail providers
PRESETS = {
    "Gmail": "imap.gmail.com",
    "GMX": "imap.gmx.net",
    "web.de": "imap.web.de",
    "iCloud": "imap.mail.me.com",
    "Yahoo": "imap.mail.yahoo.com",
    "IONOS": "imap.ionos.de",
    "T-Online": "secureimap.t-online.de",
    "Outlook / Hotmail": "outlook.office365.com",
    "Other": "",
}


# provider name
def provider_name(host):
    for name, h in PRESETS.items():
        if h and h == host.strip().lower():
            return name.split(" /")[0]
    return "Other"


# unique labels
def account_labels(accounts):
    names = [provider_name(a.host) for a in accounts]
    return [f"{n} {names[:i + 1].count(n)}" if names.count(n) > 1 else n for i, n in enumerate(names)]


# plain body
def _body_text(msg):
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    text = part.get_content()
    # strip html
    if part.get_content_type() == "text/html":
        text = BeautifulSoup(text, "html.parser").get_text("\n")
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# header addresses
def _addresses(msg, name):
    return [a.lower() for _, a in getaddresses([str(h) for h in msg.get_all(name, [])]) if a]


# load message
def _fetch_message(m, msg_id):
    _, d = m.fetch(msg_id, "(BODY.PEEK[])")
    return email.message_from_bytes(d[0][1], policy=policy.default)


# log in
def connect(host, port, user, password):
    m = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context())
    m.login(user, password)
    return m


# open account
@contextmanager
def open_account(acc):
    m = connect(acc.host, acc.port, acc.login, crypto.decrypt(acc.password_enc))
    try:
        yield m
    finally:
        m.logout()


# new mails
def fetch_since(m, since: datetime, folder="INBOX", limit=60):
    # read only
    m.select(f'"{folder}"', readonly=True)
    day = since.strftime("%d-%b-%Y")
    _, data = m.search(None, f'(SINCE "{day}")')
    ids = data[0].split()[-limit:]
    out = []
    for i in ids:
        msg = _fetch_message(m, i)
        # parse date
        try:
            when = parsedate_to_datetime(msg["Date"])
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
        except Exception:
            continue
        if when < since:
            continue
        # attachments
        atts = []
        for a in msg.iter_attachments():
            fn = a.get_filename()
            if fn:
                atts.append((fn, a.get_content_type(), a.get_payload(decode=True) or b""))
        bulk = (msg["Precedence"] or "").lower() in ("bulk", "list")
        out.append({
            "id": i.decode(),
            "from": str(msg["From"] or ""),
            "to": _addresses(msg, "To"),
            "cc": _addresses(msg, "Cc"),
            "list_id": bool(msg["List-Id"]) or bulk,
            "subject": str(msg["Subject"] or ""),
            "date": when,
            "body": _body_text(msg),
            "bulk_hint": bool(msg["List-Unsubscribe"]) or bulk,
            "attachments": atts,
        })
    return out

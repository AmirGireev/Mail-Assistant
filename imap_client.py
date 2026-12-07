import email
import imaplib
import re
import ssl
from datetime import datetime, timezone
from email import policy
from email.utils import parsedate_to_datetime

from bs4 import BeautifulSoup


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


# load message
def _fetch_message(m, msg_id):
    _, d = m.fetch(msg_id, "(BODY.PEEK[])")
    return email.message_from_bytes(d[0][1], policy=policy.default)


# log in
def connect(host, port, user, password):
    m = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context())
    m.login(user, password)
    return m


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
        out.append({
            "id": i.decode(),
            "from": str(msg["From"] or ""),
            "subject": str(msg["Subject"] or ""),
            "date": when,
            "body": _body_text(msg),
            "bulk_hint": bool(msg["List-Unsubscribe"]) or (msg["Precedence"] or "").lower() in ("bulk", "list"),
            "attachments": atts,
        })
    return out

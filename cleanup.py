import email
import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email import policy
from email.utils import parseaddr, parsedate_to_datetime
from urllib.parse import urlparse

import requests

import ai

# headers needed to judge a mail
HEADER_FIELDS = "FROM SUBJECT DATE LIST-UNSUBSCRIBE LIST-UNSUBSCRIBE-POST PRECEDENCE"

# trash folder names
TRASH_NAMES = ["Trash", "Papierkorb", "Deleted Items", "Deleted Messages", "INBOX.Trash", "[Gmail]/Trash"]

# mails per imap call
CHUNK = 100


# keep rules, one per line
def parse_rules(text):
    return [line.strip().lower() for line in (text or "").splitlines() if line.strip()]


# matches a keep rule
def is_kept(row, rules):
    hay = (row["from"] + " " + row["subject"]).lower()
    return any(rule in hay for rule in rules)


# one mail from its headers
def _parse_row(uid, flags, raw):
    msg = email.message_from_bytes(raw, policy=policy.default)
    sender = str(msg["From"] or "")
    subject = str(msg["Subject"] or "")
    try:
        when = parsedate_to_datetime(str(msg["Date"]))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
    except Exception:
        when = None
    links = re.findall(r"<([^>]+)>", str(msg["List-Unsubscribe"] or ""))
    bulk = bool(links) or str(msg["Precedence"] or "").lower() in ("bulk", "list")
    noise = (any(d in sender.lower() for d in ai.NOISE_SENDERS) or bool(ai.CODE_WORDS.search(subject)))
    return {
        "uid": uid, "from": sender, "addr": parseaddr(sender)[1].lower(), "subject": subject, "date": when,
        "flagged": "\\flagged" in flags.lower(),
        "unnecessary": bulk or noise,
        "https": [u for u in links if u.lower().startswith("https://")],
        "mailto": [u for u in links if u.lower().startswith("mailto:")],
        "one_click": "one-click" in str(msg["List-Unsubscribe-Post"] or "").lower(),
    }


# read headers of the newest mails
def scan_inbox(m, limit=500):
    m.select('"INBOX"', readonly=True)
    validity = m.response("UIDVALIDITY")[1][0]
    _, data = m.uid("search", None, "ALL")
    uids = data[0].split()[-limit:]
    rows = []
    for i in range(0, len(uids), CHUNK):
        _, parts = m.uid("fetch", b",".join(uids[i:i + CHUNK]),
                         f"(UID FLAGS BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])")
        for n, part in enumerate(parts):
            if not isinstance(part, tuple):
                continue
            # uid and flags can come before or after the header block
            tail = parts[n + 1] if n + 1 < len(parts) and isinstance(parts[n + 1], bytes) else b""
            info = part[0] + b" " + tail
            uid = re.search(rb"UID (\d+)", info)
            flags = re.search(rb"FLAGS \(([^)]*)\)", info)
            if uid:
                rows.append(_parse_row(uid[1].decode(), flags[1].decode() if flags else "", part[1]))
    for r in rows:
        r["validity"] = validity.decode()
    return rows


# one entry per sender
def unsub_targets(rows, rules):
    groups = {}
    # newest first
    for r in sorted(rows, key=lambda r: r["date"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True):
        if not (r["https"] or r["mailto"]):
            continue
        g = groups.setdefault(r["addr"] or r["from"], {"from": r["from"], "count": 0, "kept": False, "row": None})
        g["count"] += 1
        g["kept"] = g["kept"] or is_kept(r, rules)
        # prefer one-click, then link, then mailto
        if g["row"] is None or _rank(r) > _rank(g["row"]):
            g["row"] = r
    targets = []
    for g in groups.values():
        if g["kept"]:
            continue
        r = g["row"]
        method = "one-click" if r["one_click"] and r["https"] else "link" if r["https"] else "mailto"
        targets.append({"from": g["from"], "count": g["count"], "method": method,
                        "url": r["https"][0] if r["https"] else r["mailto"][0]})
    return sorted(targets, key=lambda t: -t["count"])


# better unsubscribe option
def _rank(r):
    return 2 if r["one_click"] and r["https"] else 1 if r["https"] else 0


# only public https hosts
def _check_public(url):
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname:
        raise ValueError("not an https link")
    for info in socket.getaddrinfo(p.hostname, p.port or 443, proto=socket.IPPROTO_TCP):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError("link points to a private address")


# rfc 8058 one-click request
def unsubscribe_one_click(target):
    try:
        _check_public(target["url"])
        r = requests.post(target["url"], data={"List-Unsubscribe": "One-Click"}, timeout=10,
                          allow_redirects=False, headers={"User-Agent": "MailAssistant"})
        ok = 200 <= r.status_code < 300
        return {**target, "ok": ok, "info": "done" if ok else f"server answered {r.status_code}"}
    except Exception as e:
        return {**target, "ok": False, "info": str(e)[:80]}


# unsubscribe in parallel
def unsubscribe_all(targets):
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(unsubscribe_one_click, targets))


# mails to delete
def delete_candidates(rows, rules):
    return [r for r in rows if r["unnecessary"] and not r["flagged"] and not is_kept(r, rules)]


# trash folder of a mailbox
def find_trash(m):
    _, lines = m.list()
    for raw in lines:
        s = raw.decode(errors="ignore")
        mt = re.match(r'\((?P<flags>.*?)\)\s+"?(?P<delim>[^"\s]+)"?\s+(?P<name>.+)', s)
        if mt and "\\trash" in mt["flags"].lower():
            return mt["name"].strip().strip('"')
    for name in TRASH_NAMES:
        if m.select(f'"{name}"', readonly=True)[0] == "OK":
            return name
    return None


# move mails to the trash, never delete for good
def move_to_trash(m, rows):
    # plain expunge would also remove mails the user flagged earlier
    if "UIDPLUS" not in m.capabilities:
        raise RuntimeError("This server cannot delete safely (UIDPLUS missing)")
    trash = find_trash(m)
    if not trash:
        raise RuntimeError("Trash folder not found")
    m.select('"INBOX"')
    # ids only mean something for the same inbox state
    if rows and m.response("UIDVALIDITY")[1][0].decode() != rows[0]["validity"]:
        raise RuntimeError("Mailbox changed since the scan, scan again")
    uids = [r["uid"].encode() for r in rows]
    for i in range(0, len(uids), CHUNK):
        chunk = b",".join(uids[i:i + CHUNK])
        # only remove from inbox after the copy worked
        if m.uid("copy", chunk, f'"{trash}"')[0] != "OK":
            raise RuntimeError("Could not copy mails to the trash")
        m.uid("store", chunk, "+FLAGS", "(\\Deleted)")
        # only our mails, not others already flagged
        m.uid("expunge", chunk)
    return len(uids)

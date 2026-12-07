import email
import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email import policy
from email.utils import parseaddr, parsedate_to_datetime
from urllib.parse import urlparse

import requests

# headers needed to find unsubscribe links
HEADER_FIELDS = "FROM SUBJECT DATE LIST-UNSUBSCRIBE LIST-UNSUBSCRIBE-POST"

# trash folder names
TRASH_NAMES = ["Trash", "Papierkorb", "Deleted Items", "Deleted Messages", "INBOX.Trash", "[Gmail]/Trash"]

# mails per imap call
CHUNK = 100

# month names for imap dates (strftime depends on the language of the system)
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# addresses that are safe to put into an imap search
SAFE_ADDR = re.compile(r"^[\w.+'@-]+$", re.ASCII)


# keep rules, one per line
def parse_rules(text):
    return [line.strip().lower() for line in (text or "").splitlines() if line.strip()]


# add a rule to the saved text
def add_rule(text, rule):
    rules = parse_rules(text)
    rule = rule.strip().lower()
    return "\n".join(rules if rule in rules else rules + [rule])


# remove a rule from the saved text
def remove_rule(text, rule):
    return "\n".join(r for r in parse_rules(text) if r != rule.strip().lower())


# matches a keep rule
def is_kept(row, rules):
    hay = (row["from"] + " " + row["subject"]).lower()
    return any(rule in hay for rule in rules)


# one mail from its headers
def _parse_row(raw):
    msg = email.message_from_bytes(raw, policy=policy.default)
    sender = str(msg["From"] or "")
    try:
        when = parsedate_to_datetime(str(msg["Date"]))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
    except Exception:
        when = None
    links = re.findall(r"<([^>]+)>", str(msg["List-Unsubscribe"] or ""))
    return {
        "from": sender, "addr": parseaddr(sender)[1].lower(), "subject": str(msg["Subject"] or ""), "date": when,
        "https": [u for u in links if u.lower().startswith("https://")],
        "mailto": [u for u in links if u.lower().startswith("mailto:")],
        "one_click": "one-click" in str(msg["List-Unsubscribe-Post"] or "").lower(),
    }


# imap date like 07-Dec-2026
def _imap_date(when):
    return f"{when.day:02d}-{MONTHS[when.month - 1]}-{when.year}"


# read headers of the newest mails, optionally only since a point in time; returns rows and how many were left out
def scan_inbox(m, limit=5000, since=None):
    m.select('"INBOX"', readonly=True)
    # imap only knows days, one day extra so no mail is missed (time zones)
    criteria = f'(SINCE "{_imap_date(since.astimezone(timezone.utc) - timedelta(days=1))}")' if since else "ALL"
    _, data = m.search(None, criteria)
    found = data[0].split()
    ids = found[-limit:]
    rows = []
    for i in range(0, len(ids), CHUNK):
        _, parts = m.fetch(b",".join(ids[i:i + CHUNK]), f"(BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])")
        rows += [_parse_row(p[1]) for p in parts if isinstance(p, tuple)]
    return rows, len(found) - len(ids)


# one entry per sender
def unsub_targets(rows, rules):
    groups = {}
    # newest first
    for r in sorted(rows, key=lambda r: r["date"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True):
        if not (r["https"] or r["mailto"]):
            continue
        key = r["addr"] or r["from"]
        g = groups.setdefault(key, {"key": key, "from": r["from"], "count": 0, "kept": False, "row": None,
                                    "accs": set()})
        g["count"] += 1
        g["kept"] = g["kept"] or is_kept(r, rules)
        g["accs"].add(r.get("acc"))
        # prefer one-click, then link, then mailto
        if g["row"] is None or _rank(r) > _rank(g["row"]):
            g["row"] = r
    targets = []
    for g in groups.values():
        if g["kept"]:
            continue
        r = g["row"]
        method = "one-click" if r["one_click"] and r["https"] else "link" if r["https"] else "mailto"
        targets.append({"key": g["key"], "from": g["from"], "count": g["count"], "method": method,
                        "accs": sorted(a for a in g["accs"] if a is not None),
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


# of the found mails, only those really from this address
def _from_exactly(m, uids, addr):
    keep = []
    for i in range(0, len(uids), CHUNK):
        _, parts = m.uid("fetch", b",".join(uids[i:i + CHUNK]), "(UID BODY.PEEK[HEADER.FIELDS (FROM)])")
        for n, part in enumerate(parts):
            if not isinstance(part, tuple):
                continue
            # uid can come before or after the header block
            tail = parts[n + 1] if n + 1 < len(parts) and isinstance(parts[n + 1], bytes) else b""
            uid = re.search(rb"UID (\d+)", part[0] + b" " + tail)
            sender = email.message_from_bytes(part[1], policy=policy.default)["From"]
            if uid and parseaddr(str(sender or ""))[1].lower() == addr:
                keep.append(uid[1])
    return keep


# move all inbox mails of these senders to the trash, never delete for good
def trash_from_senders(m, addrs):
    # plain expunge would also remove mails the user flagged earlier
    if "UIDPLUS" not in m.capabilities:
        raise RuntimeError("This server cannot delete safely (UIDPLUS missing)")
    trash = find_trash(m)
    if not trash:
        raise RuntimeError("Trash folder not found")
    m.select('"INBOX"')
    moved = 0
    for addr in addrs:
        if not SAFE_ADDR.match(addr):
            continue
        _, data = m.uid("search", None, "FROM", f'"{addr}"')
        uids = _from_exactly(m, data[0].split(), addr)
        for i in range(0, len(uids), CHUNK):
            chunk = b",".join(uids[i:i + CHUNK])
            # only remove from inbox after the copy worked
            if m.uid("copy", chunk, f'"{trash}"')[0] != "OK":
                raise RuntimeError("Could not copy mails to the trash")
            m.uid("store", chunk, "+FLAGS", "(\\Deleted)")
            m.uid("expunge", chunk)
        moved += len(uids)
    return moved

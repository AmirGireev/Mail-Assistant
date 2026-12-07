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

# headers needed to find unsubscribe links
HEADER_FIELDS = "FROM SUBJECT DATE LIST-UNSUBSCRIBE LIST-UNSUBSCRIBE-POST"

# mails per imap call
CHUNK = 100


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


# read headers of the newest mails
def scan_inbox(m, limit=500):
    m.select('"INBOX"', readonly=True)
    _, data = m.search(None, "ALL")
    ids = data[0].split()[-limit:]
    rows = []
    for i in range(0, len(ids), CHUNK):
        _, parts = m.fetch(b",".join(ids[i:i + CHUNK]), f"(BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])")
        rows += [_parse_row(p[1]) for p in parts if isinstance(p, tuple)]
    return rows


# one entry per sender
def unsub_targets(rows, rules):
    groups = {}
    # newest first
    for r in sorted(rows, key=lambda r: r["date"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True):
        if not (r["https"] or r["mailto"]):
            continue
        key = r["addr"] or r["from"]
        g = groups.setdefault(key, {"key": key, "from": r["from"], "count": 0, "kept": False, "row": None})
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
        targets.append({"key": g["key"], "from": g["from"], "count": g["count"], "method": method,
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

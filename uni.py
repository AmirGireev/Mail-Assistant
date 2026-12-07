import re
from email.utils import parseaddr

import cleanup

# automatic sender names
NOREPLY = ("no-reply", "noreply", "donotreply", "do-not-reply")

# group names
GROUP_PARTS = ("studierende", "studierenden", "studenten", "studis", "verteiler", "mitarbeitende",
               "lehrende", "newsletter", "rundmail")
GROUP_NAMES = ("alle", "all", "info", "student", "students", "studierender", "mitarbeiter", "professoren")


# uni domain
def uni_domain(host):
    parts = host.strip().lower().split(".")
    return ".".join(parts[-2:])


# on campus
def _from_uni(addr, domain):
    d = addr.rpartition("@")[2]
    return d == domain or d.endswith("." + domain)


# group address
def _is_group(addr):
    local = addr.partition("@")[0]
    return local in GROUP_NAMES or any(w in local for w in GROUP_PARTS)


# own addresses
def parse_addrs(text):
    return {a for a in re.split(r"[\s,;]+", (text or "").lower()) if a}


# only me (guess)
def _only_to_me(mail):
    return (len(mail["to"]) == 1 and not mail["cc"] and not mail["list_id"]
            and not _is_group(mail["to"][0]))


# me in to or cc
def _addressed_to_me(mail, mine):
    return not mail["list_id"] and any(a in mine for a in mail["to"] + mail["cc"])


# mail verdict
def verdict(mail, domain, rules, mine=()):
    addr = parseaddr(mail["from"])[1].lower()
    on_campus = _from_uni(addr, domain)
    # moodle
    if "moodle" in mail["from"].lower():
        return "keep"
    # no-reply mails
    if on_campus and addr.startswith(NOREPLY):
        return "keep"
    # own always-keep list
    if cleanup.is_kept(mail, rules):
        return "keep"
    # external senders
    if not on_campus:
        return "ai"
    # own addresses known, else guess
    personal = _addressed_to_me(mail, mine) if mine else _only_to_me(mail)
    return "keep" if personal else "drop"

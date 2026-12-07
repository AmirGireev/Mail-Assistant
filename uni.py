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


# only me
def _only_to_me(mail):
    return (len(mail["to"]) == 1 and not mail["cc"] and not mail["list_id"]
            and not _is_group(mail["to"][0]))


# mail verdict
def verdict(mail, domain, rules):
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
    # only to me
    return "keep" if _only_to_me(mail) else "drop"

from email.utils import parseaddr

import cleanup

# automatic sender names
NOREPLY = ("no-reply", "noreply", "donotreply", "do-not-reply")

# recipient names that are groups, not a person
GROUP_PARTS = ("studierende", "studierenden", "studenten", "studis", "verteiler", "mitarbeitende",
               "lehrende", "newsletter", "rundmail")
GROUP_NAMES = ("alle", "all", "info", "student", "students", "studierender", "mitarbeiter", "professoren")


# domain of the university, from the imap host
def uni_domain(host):
    parts = host.strip().lower().split(".")
    return ".".join(parts[-2:])


# sender belongs to the university
def _from_uni(addr, domain):
    d = addr.rpartition("@")[2]
    return d == domain or d.endswith("." + domain)


# address of a group like studierende@
def _is_group(addr):
    local = addr.partition("@")[0]
    return local in GROUP_NAMES or any(w in local for w in GROUP_PARTS)


# mail goes to one person only
def _only_to_me(mail):
    return (len(mail["to"]) == 1 and not mail["cc"] and not mail["list_id"]
            and not _is_group(mail["to"][0]))


# keep / drop / ai for one mail
def verdict(mail, domain, rules):
    addr = parseaddr(mail["from"])[1].lower()
    on_campus = _from_uni(addr, domain)
    # moodle (name or address)
    if "moodle" in mail["from"].lower():
        return "keep"
    # automatic mails of the university
    if on_campus and addr.startswith(NOREPLY):
        return "keep"
    # own always-keep list
    if cleanup.is_kept(mail, rules):
        return "keep"
    # outside the university: normal ai filter
    if not on_campus:
        return "ai"
    # only to me (rundmails go to a list or bcc)
    return "keep" if _only_to_me(mail) else "drop"

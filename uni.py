from email.utils import parseaddr

import cleanup

# automatic sender names
NOREPLY = ("no-reply", "noreply", "donotreply", "do-not-reply")


# domain of the university, from the imap host
def uni_domain(host):
    parts = host.strip().lower().split(".")
    return ".".join(parts[-2:])


# sender belongs to the university
def _from_uni(addr, domain):
    d = addr.rpartition("@")[2]
    return d == domain or d.endswith("." + domain)


# keep / drop / ai for one mail
def verdict(mail, domain, rules):
    name, addr = parseaddr(mail["from"])
    addr = addr.lower()
    on_campus = _from_uni(addr, domain)
    # moodle
    if "moodle" in name.lower():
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
    if len(mail["to"]) == 1 and not mail["cc"] and not mail["list_id"]:
        return "keep"
    return "drop"

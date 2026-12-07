import time
from datetime import datetime, timedelta, timezone

from email.utils import parseaddr

import ai
import attachments
import cleanup
import crypto
import imap_client
import uni

# days per interval
INTERVAL_DAYS = {"daily": 1, "every_3_days": 3, "weekly": 7}

# mails per ai call
BATCH_SIZE = 15


# attachment text
def _add_attachment_text(mails, cl):
    for mail in mails:
        texts = []
        for fn, ct, data in mail["attachments"][:5]:
            text, needs_vision = attachments.extract(fn, ct, data)
            # scanned files
            if needs_vision and len(data) < 10_000_000:
                mime = "application/pdf" if fn.lower().endswith(".pdf") else ct
                try:
                    text = cl.describe_file(data, mime)
                except Exception:
                    text = ""
            if text:
                texts.append(f"[{fn}] {text[:3000]}")
        mail["att_text"] = "\n".join(texts)


# clean sentence
def _point(text):
    return str(text).strip().lstrip("-•*– ").strip()


# build message, one block per mailbox
def format_digest(sections, order, failed):
    lines = ["📬 *Mail summary*", ""]
    if not sections:
        lines.append("• Nothing important today 🎉")
    for label in order:
        if label not in sections:
            continue
        if label:
            lines.append(f"*{label}:*")
        for name, points in sections[label]:
            lines.append(f"• *{name}*: {points[0]}")
            lines += [f"   • {p}" for p in points[1:]]
        lines.append("")

    # failed mailboxes
    if failed:
        lines.append("⚠️ Could not read: " + ", ".join(failed))
    return "\n".join(lines).strip()


# read all mailboxes
def _fetch_all(u, since):
    mails, failed = [], []
    ready = [a for a in u.accounts if a.ready]
    labels = imap_client.account_labels(ready)
    for n, acc in enumerate(ready):
        try:
            m = imap_client.connect(acc.host, acc.port, acc.login, crypto.decrypt(acc.password_enc))
            try:
                found = imap_client.fetch_since(m, since)
            finally:
                m.logout()
        except Exception as e:
            print(f"{u.username}: mailbox {acc.login} failed: {e}")
            failed.append(labels[n])
            continue
        # university mailbox: drop mass mails
        if acc.uni_mode:
            domain, rules = uni.uni_domain(acc.host), cleanup.parse_rules(acc.uni_keep)
            verdicts = [(mail, uni.verdict(mail, domain, rules)) for mail in found]
            found = [mail for mail, v in verdicts if v != "drop"]
            for mail, v in verdicts:
                mail["keep"] = v == "keep"
        # ids repeat across mailboxes
        for mail in found:
            mail["id"] = f"{n}-{mail['id']}"
            mail["label"] = labels[n]
        mails += found
    # all failed: do not report "nothing important"
    if ready and len(failed) == len(ready):
        raise RuntimeError("Could not read any mailbox: " + ", ".join(failed))
    return mails, failed, labels


# full run
def run_for_user(u):
    now = datetime.now(timezone.utc)
    since = u.last_run or now - timedelta(days=INTERVAL_DAYS[u.frequency])

    # read mails
    mails, failed, labels = _fetch_all(u, since)
    # drop noise
    mails = [mail for mail in mails if mail.get("keep") or not ai.is_noise(mail)]
    cl = ai.get_provider(u)

    # attachments
    if u.feat_attachments:
        _add_attachment_text(mails, cl)

    # classify batches
    results = []
    for i in range(0, len(mails), BATCH_SIZE):
        results += ai.analyse_batch(cl, mails[i:i + BATCH_SIZE], now.date().isoformat())
        time.sleep(5)
    by_id = {mail["id"]: mail for mail in mails}

    # always-keep mails are listed even if the ai skipped them
    for mail in mails:
        if not mail.get("keep"):
            continue
        r = next((r for r in results if r["id"] == mail["id"]), None)
        if r is None:
            r = {"id": mail["id"], "sender_name": parseaddr(mail["from"])[0] or mail["from"], "points": []}
            results.append(r)
        r["important"] = True
    important = [r for r in results if r["important"]]

    # group by mailbox, at most two points per mail
    sections = {}
    for r in important:
        mail = by_id.get(r["id"])
        points = [p for p in map(_point, r.get("points") or []) if p][:2] or [mail["subject"] if mail else "(no details)"]
        sections.setdefault(mail["label"] if mail else "", []).append((r.get("sender_name") or "?", points))

    # build text
    text = format_digest(sections, labels + [""], failed)

    # token log
    print(f"{u.username}: model={cl.name} tokens_in={cl.tokens_in} tokens_out={cl.tokens_out}")

    # skip empty
    if not important and not u.feat_send_if_empty and not failed:
        text = None
    return text

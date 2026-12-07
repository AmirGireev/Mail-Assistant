import time
from datetime import datetime, timedelta, timezone

import ai
import attachments
import calendar_links
import crypto
import imap_client

# days per interval
INTERVAL_DAYS = {"daily": 1, "every_3_days": 3, "weekly": 7}

# mails per ai call
BATCH_SIZE = 15


# one bullet
def _bullet(text, clean=False):
    # strip markers
    if clean:
        text = text.strip().lstrip("-•*– ")
    return "• " + text.strip()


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


# build message
def format_digest(u, important, failed, cl):
    lines = ["📬 *Mail summary*", ""]
    if not important:
        lines.append("• Nothing important today 🎉")
    # short mode
    elif u.summary_mode == "short":
        for sentence in ai.short_summary(cl, important).splitlines():
            if sentence.strip():
                lines.append(_bullet(sentence, clean=True))
        events = [r for r in important if r.get("cal_link")]
        if events:
            lines += ["", "📅 *Add to calendar*"]
            for r in events:
                lines.append(f"• {r['event']['title']}")
                lines.append(r["cal_link"])
    # per email
    else:
        for r in important:
            lines.append(_bullet(f"*{r['sender_name']}*: {r['one_sentence']}"))
            if r.get("cal_link"):
                lines.append("   📅 Add to calendar:")
                lines.append("   " + r["cal_link"])

    # failed mailboxes
    if failed:
        lines += ["", "⚠️ Could not read: " + ", ".join(failed)]
    return "\n".join(lines)


# read all mailboxes
def _fetch_all(u, since):
    mails, failed = [], []
    ready = [a for a in u.accounts if a.ready]
    for n, acc in enumerate(ready):
        try:
            m = imap_client.connect(acc.host, acc.port, acc.login, crypto.decrypt(acc.password_enc))
            try:
                found = imap_client.fetch_since(m, since)
            finally:
                m.logout()
        except Exception as e:
            print(f"{u.username}: mailbox {acc.login} failed: {e}")
            failed.append(acc.login)
            continue
        # ids repeat across mailboxes
        for mail in found:
            mail["id"] = f"{n}-{mail['id']}"
        mails += found
    # all failed: do not report "nothing important"
    if ready and len(failed) == len(ready):
        raise RuntimeError("Could not read any mailbox: " + ", ".join(failed))
    return mails, failed


# full run
def run_for_user(u):
    now = datetime.now(timezone.utc)
    since = u.last_run or now - timedelta(days=INTERVAL_DAYS[u.frequency])

    # read mails
    mails, failed = _fetch_all(u, since)
    # drop noise
    mails = [mail for mail in mails if not ai.is_noise(mail)]
    cl = ai.get_provider(u)

    # attachments
    if u.feat_attachments:
        _add_attachment_text(mails, cl)

    # classify batches
    results = []
    for i in range(0, len(mails), BATCH_SIZE):
        results += ai.analyse_batch(cl, mails[i:i + BATCH_SIZE], u.sensitivity, now.date().isoformat())
        time.sleep(5)
    important = [r for r in results if r["important"]]

    # calendar links
    if u.feat_calendar:
        for r in important:
            if r.get("event"):
                r["cal_link"] = calendar_links.event_link(u.calendar_type, r["event"])

    # build text
    text = format_digest(u, important, failed, cl)

    # token log
    print(f"{u.username}: model={cl.name} tokens_in={cl.tokens_in} tokens_out={cl.tokens_out}")

    # skip empty
    if not important and not u.feat_send_if_empty and not failed:
        text = None
    return text

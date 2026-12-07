import secrets
from zoneinfo import available_timezones

import bcrypt
import streamlit as st
from sqlalchemy.exc import IntegrityError

import ai
import cleanup
import config
import crypto
import db
import imap_client
import notifier
import pipeline
import telegram_bot

# page setup
st.set_page_config(page_title="Mail Assistant", page_icon="📬")

# mail providers
PRESETS = imap_client.PRESETS

# provider hints
HINTS = {
    "Gmail": "Turn on 2-step verification, then create an **App password** (Google Account → Security).",
    "GMX": "Settings → enable POP3/IMAP access. Use an app password if 2FA is on.",
    "web.de": "Settings → enable POP3/IMAP access. Use an app password if 2FA is on.",
    "iCloud": "Create an **app-specific password** at appleid.apple.com.",
    "Yahoo": "Create an app password in your Yahoo account security settings.",
    "IONOS": "Your normal mailbox password works.",
    "T-Online": "Use the special 'email password' from the T-Online customer center.",
    "Other": "Check your provider's IMAP help page for the host name.",
}

# choice lists
FREQUENCIES = {"daily": "Daily", "every_3_days": "Every 3 days", "weekly": "Weekly"}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
CHANNELS = {"whatsapp": "WhatsApp (CallMeBot)", "telegram": "Telegram"}
TIMEZONES = sorted(available_timezones())

# whatsapp guide
STEP4A = """**WhatsApp via CallMeBot (done once, from your own phone)**

1. Open https://www.callmebot.com and copy the **current bot phone number** (it has changed before).
   If the page says *"The bot is currently full"*, use Telegram instead and try again later.
2. Save that number as a contact, then send it this exact WhatsApp message:
   `I allow callmebot to send me messages`
3. Wait for the reply with your **API key** (nothing after 2 minutes? try again after 24 hours).
4. Enter your number (with country code, e.g. +49...) and the API key here."""

# telegram guide
STEP4B = """**Telegram (free, official)**

1. Install Telegram on your phone.
2. Click **"1. Open Telegram and press Start"** below and press **Start** in the chat that opens.
3. Come back here and click **"2. I pressed Start"**. That's it."""


# setup progress
def mailbox_ready(u):
    return any(a.ready for a in u.accounts)


# next run text
def schedule_text(u):
    when = f"{u.send_hour:02d}:00 ({u.timezone})"
    if u.frequency == "weekly":
        return f"every {WEEKDAYS[int(u.send_weekday or 0)]} at {when}"
    return f"{FREQUENCIES.get(u.frequency, 'daily').lower()} at {when}"


# status banner
def show_status(u):
    todo = []
    if not mailbox_ready(u):
        todo.append("**1 · Mailbox**: connect your email account")
    if not notifier.is_configured(u):
        todo.append("**2 · Notifications**: choose where the summary should arrive")
    if todo:
        st.warning("**Not working yet.** Still to do:\n\n" + "\n".join(f"- {t}" for t in todo)
                   + "\n\nOpen the tabs below, in order.")
    elif not u.enabled:
        st.warning("Setup is complete, but the assistant is **switched off**. Turn on the switch at the top right.")
    else:
        st.success(f"**All set.** You get a summary {schedule_text(u)}. "
                   "Use the **5 · Test** tab to see one right now.")


# password field
def secret_input(label, saved, key):
    return st.text_input(label, type="password", key=key,
                         placeholder="•••••••• saved (leave empty to keep)" if saved else "")


# saved choice
def index_of(options, value, default=0):
    return options.index(value) if value in options else default


# store secret
def autosave_secret(user, attr, value):
    if not value:
        return
    # skip unchanged
    try:
        unchanged = crypto.decrypt(getattr(user, attr)) == value
    except Exception:
        unchanged = False
    if not unchanged:
        setattr(user, attr, crypto.encrypt(value))


# login page
def login_box():
    st.title("📬 Mail Assistant")
    tab_in, tab_up = st.tabs(["Log in", "Register"])

    # log in
    with tab_in:
        # enter submits
        with st.form("login_form"):
            u = st.text_input("Username")
            p = st.text_input("Password", type="password")
            go = st.form_submit_button("Log in")
        if go:
            with db.Session() as s:
                row = s.query(db.User).filter_by(username=u.strip()).first()
                if row and bcrypt.checkpw(p.encode(), row.password_hash.encode()):
                    st.session_state.uid = row.id
                    st.rerun()
                else:
                    st.error("Wrong username or password")

    # register
    with tab_up:
        with st.form("register_form"):
            u = st.text_input("Choose a username")
            p = st.text_input("Choose a password (min. 8 characters)", type="password")
            code = st.text_input("Invite code")
            go = st.form_submit_button("Create account")
        if go:
            expected = config.get("INVITE_CODE")
            if not expected or not secrets.compare_digest(code.encode(), str(expected).encode()):
                st.error("Invalid invite code")
            elif len(u.strip()) < 3 or len(p) < 8:
                st.error("Username needs 3+ characters and password 8+ characters")
            else:
                try:
                    with db.Session() as s:
                        s.add(db.User(username=u.strip(),
                                      password_hash=bcrypt.hashpw(p.encode(), bcrypt.gensalt()).decode()))
                        s.commit()
                    st.success("Account created, now log in.")
                except IntegrityError:
                    st.error("That username is taken")


# login gate
if "uid" not in st.session_state:
    login_box()
    st.stop()

with db.Session() as s:
    # load user
    user = s.get(db.User, st.session_state.uid)
    if user is None:
        st.session_state.clear()
        st.rerun()
    assert user is not None

    # header
    head, power, out = st.columns([3, 1.3, 1])
    head.title("📬 Mail Assistant")
    user.enabled = power.toggle("Assistant on", value=user.enabled)
    if out.button("Log out"):
        st.session_state.clear()
        st.rerun()
    st.caption(f"Logged in as **{user.username}** · Everything you change is saved automatically. "
               "The assistant reads your inbox, picks out what matters and sends you a short summary.")

    # filled after the tabs
    status_box = st.container()

    tab_mail, tab_notify, tab_set, tab_clean, tab_prev = st.tabs(
        ["1 · Mailbox", "2 · Notifications", "3 · Schedule", "4 · Cleanup", "5 · Test"])

    # ---------------------------------------------------------- mailbox
    with tab_mail:
        st.subheader("Connect your mailboxes")
        st.caption("**Required.** Add one or more mailboxes. For each one choose the provider, "
                   "create an app password (not your normal password) and enter it below.")
        # always show one form
        if not user.accounts:
            user.accounts.append(db.MailAccount())
            s.commit()
        names = list(PRESETS)
        for n, acc in enumerate(list(user.accounts), 1):
            key = f"acc{acc.id}"
            with st.expander(acc.login or f"Mailbox {n}", expanded=not acc.ready):
                current = next((p for p in names if PRESETS[p] and PRESETS[p] == acc.host),
                               "Other" if acc.host else names[0])
                provider = st.selectbox("Email provider", names, index=names.index(current), key=f"{key}_provider")
                if provider.startswith("Outlook"):
                    st.warning("Outlook.com / Hotmail no longer accept simple passwords over IMAP. "
                               "This needs the optional OAuth step (Step 17).")
                elif provider in HINTS:
                    st.info(f"**How to get the password:** {HINTS[provider]}")

                # host choice
                if provider == "Other":
                    host = st.text_input("IMAP host", value=acc.host, key=f"{key}_host")
                else:
                    host = PRESETS[provider]

                # university mail
                if provider == "Other":
                    acc.uni_mode = st.checkbox(
                        "Uni mail", value=acc.uni_mode, key=f"{key}_uni",
                        help="Only important university mails get through.")
                    if acc.uni_mode:
                        st.caption("Always kept: Moodle mails, no-reply mails of your university and mails sent "
                                   "only to you. Mass mails of your university (e.g. to a student list) are "
                                   "dropped. Mails from outside the university are sorted by the AI as usual.")
                        acc.uni_keep = st.text_area(
                            "Always keep (one per line)", value=acc.uni_keep, height=90, key=f"{key}_unikeep",
                            placeholder="pruefungsamt\nprof.name",
                            help="A sender or subject containing one of these words is always kept.")
                else:
                    acc.uni_mode = False
                address = st.text_input("Email address / login", value=acc.login, key=f"{key}_login")
                new_pw = secret_input("App password", acc.password_enc, f"{key}_pw")

                # auto save
                acc.port = 993
                acc.login = address.strip()
                if address.strip():
                    acc.host = host.strip()
                autosave_secret(acc, "password_enc", new_pw)

                # check login
                if acc.ready:
                    st.caption("✅ Mailbox details saved. Check that they work:")
                test, remove = st.columns(2)
                if test.button("Test connection", key=f"{key}_test", disabled=not acc.ready):
                    try:
                        with st.spinner("Connecting..."):
                            imap_client.connect(acc.host, acc.port, acc.login,
                                                crypto.decrypt(acc.password_enc)).logout()
                        st.success("Connection works ✅ Next: open the **2 · Notifications** tab.")
                    except Exception as e:
                        st.error(f"Could not connect: {e}")
                if len(user.accounts) > 1 and remove.button("Remove this mailbox", key=f"{key}_remove"):
                    user.accounts.remove(acc)
                    s.commit()
                    st.rerun()

        if st.button("➕ Add another mailbox"):
            user.accounts.append(db.MailAccount())
            s.commit()
            st.rerun()

    # ---------------------------------------------------- notifications
    with tab_notify:
        st.subheader("Where should the summary arrive?")
        st.caption("**Required.** Pick a channel and connect it once. Follow the steps below.")
        keys = list(CHANNELS)
        user.notify_channel = st.radio("Send my summary via", keys, format_func=CHANNELS.get,
                                       index=index_of(keys, user.notify_channel), horizontal=True)
        with st.expander("Step-by-step guide", expanded=not notifier.is_configured(user)):
            st.markdown(STEP4A if user.notify_channel == "whatsapp" else STEP4B)

        # whatsapp
        if user.notify_channel == "whatsapp":
            user.wa_phone = st.text_input("WhatsApp number (with country code, e.g. +49...)",
                                          value=user.wa_phone).strip()
            autosave_secret(user, "wa_apikey_enc", secret_input("CallMeBot API key", user.wa_apikey_enc, "wa_key"))
        # telegram
        else:
            if not user.tg_link_code:
                user.tg_link_code = secrets.token_urlsafe(8)
                s.commit()
            try:
                st.link_button("1. Open Telegram and press Start", telegram_bot.link_for(user.tg_link_code))
            except Exception as e:
                st.error(f"Telegram bot is not set up on the server (TELEGRAM_BOT_TOKEN): {e}")
            if st.button("2. I pressed Start"):
                try:
                    cid = telegram_bot.find_chat_id(user.tg_link_code)
                except Exception as e:
                    cid = None
                    st.error(f"Could not reach Telegram: {e}")
                if cid:
                    user.tg_chat_id = str(cid)
                    s.commit()
                    st.success("Telegram connected ✅")
                else:
                    st.error("Not found yet. Press Start in Telegram, wait a few seconds, then try again.")
            if user.tg_chat_id:
                st.caption("✅ Telegram is connected")

        # check channel
        st.divider()
        ready = notifier.is_configured(user)
        if ready:
            st.caption("✅ Channel saved. Check that messages arrive:")
        if st.button("Send a test message", disabled=not ready):
            try:
                notifier.send(user, "✅ Mail Assistant is connected. Your summaries will arrive here.")
                st.success("Sent. Check your phone.")
            except Exception as e:
                st.error(f"Could not send: {e}")

    # ------------------------------------------------------- settings
    with tab_set:
        st.subheader("When and what")
        st.caption("**Optional.** The defaults work. Change them only if you want to.")

        # schedule
        st.markdown("##### When do you want your summary?")
        freq_keys = list(FREQUENCIES)
        user.frequency = st.selectbox("How often?", freq_keys, format_func=FREQUENCIES.get,
                                      index=index_of(freq_keys, user.frequency))
        if user.frequency == "weekly":
            user.send_weekday = WEEKDAYS.index(
                st.selectbox("On which day?", WEEKDAYS, index=int(user.send_weekday or 0)))
        user.send_hour = st.slider("Send at (hour, 0-23)", 0, 23, int(user.send_hour))
        tz_index = index_of(TIMEZONES, user.timezone, default=TIMEZONES.index("Europe/Berlin"))
        user.timezone = st.selectbox("Time zone", TIMEZONES, index=tz_index)

        # summary options
        st.divider()
        st.markdown("##### What should be in it?")
        user.feat_send_if_empty = st.toggle("Message me even if nothing is important",
                                            value=user.feat_send_if_empty)

        # feature toggles
        st.divider()
        st.markdown("##### Extras")
        user.feat_attachments = st.toggle("Read attachments", value=user.feat_attachments)

        # ai model
        with st.expander("Advanced: AI model and own API key"):
            prov_keys = list(ai.PROVIDERS)
            user.ai_provider = st.selectbox("AI model", prov_keys, format_func=ai.PROVIDERS.get,
                                            index=index_of(prov_keys, user.ai_provider))
            if user.ai_provider == "claude":
                autosave_secret(user, "anthropic_key_enc", secret_input(
                    "Own Anthropic API key (optional, otherwise the shared key is used)",
                    user.anthropic_key_enc, "ak"))
            else:
                autosave_secret(user, "gemini_key_enc", secret_input(
                    "Own Gemini API key (optional, otherwise the shared key is used)",
                    user.gemini_key_enc, "gk"))

    # ---------------------------------------------------------- cleanup
    with tab_clean:
        st.subheader("Clean up your inbox")
        st.caption("**Optional.** Cancel newsletters and ads, and clear out useless mails. Nothing happens "
                   "until you confirm. Deleted mails go to the trash folder, they are not erased for good.")
        if msg := st.session_state.pop("clean_msg", None):
            st.success(msg)
        limit = st.number_input("How many of the newest inbox mails should be checked?",
                                min_value=50, max_value=5000, value=500, step=50)
        if st.button("Scan my inbox", disabled=not mailbox_ready(user)):
            found, errors = [], []
            with st.spinner("Reading mail headers..."):
                for acc in user.accounts:
                    if not acc.ready:
                        continue
                    try:
                        m = imap_client.connect(acc.host, acc.port, acc.login, crypto.decrypt(acc.password_enc))
                        try:
                            rows = cleanup.scan_inbox(m, int(limit))
                        finally:
                            m.logout()
                    except Exception as e:
                        errors.append(f"Could not read {acc.login}: {e}")
                        continue
                    for r in rows:
                        r["acc"], r["login"] = acc.id, acc.login
                    found += rows
            st.session_state.update(scan=found, scan_errors=errors, unsub_done=set(), unsub_result=[])
        for err in st.session_state.get("scan_errors", []):
            st.error(err)
        scan = st.session_state.get("scan")
        if scan is None:
            st.info("Click **Scan my inbox** first. It only reads headers (sender, subject), no mail text.")

        col_unsub, col_del = st.columns(2)

        # unsubscribe
        with col_unsub:
            st.markdown("##### 🔕 Unsubscribe")
            st.caption("Cancels newsletters, ads and similar mailings via the unsubscribe link in the mails.")
            user.keep_unsub = st.text_area(
                "Keep these (one per line)", value=user.keep_unsub, height=110, key="keep_unsub",
                placeholder="amazon\nuni-newsletter",
                help="A sender or subject containing one of these words is NOT cancelled.")
            if scan is not None:
                done = st.session_state.get("unsub_done", set())
                targets = [t for t in cleanup.unsub_targets(scan, cleanup.parse_rules(user.keep_unsub))
                           if t["from"] not in done]
                result = st.session_state.get("unsub_result", [])
                failed = {r["from"]: r for r in result if not r["ok"]}
                auto = [t for t in targets if t["method"] == "one-click" and t["from"] not in failed]
                manual = []
                for t in targets:
                    if t not in auto:
                        why = failed.get(t["from"], {}).get("info")
                        how = f"link (automatic failed: {why})" if why else t["method"]
                        manual.append({**t, "method": how})
                st.write(f"**{len(targets)}** senders with an unsubscribe option: "
                         f"{len(auto)} can be cancelled automatically, {len(manual)} need a click from you.")
                if result and any(r["ok"] for r in result):
                    st.success(f"Unsubscribed from {sum(r['ok'] for r in result)} senders.")
                if auto:
                    st.dataframe([{"Sender": t["from"], "Mails": t["count"]} for t in auto],
                                 hide_index=True, width="stretch")
                    if st.button(f"Unsubscribe from {len(auto)} senders"):
                        with st.spinner("Unsubscribing..."):
                            result = cleanup.unsubscribe_all(auto)
                        st.session_state["unsub_result"] = result
                        st.session_state["unsub_done"] = done | {r["from"] for r in result if r["ok"]}
                        st.rerun()
                if manual:
                    st.caption("Open these yourself:")
                    st.dataframe([{"Sender": t["from"], "How": t["method"], "Link": t["url"]} for t in manual[:50]],
                                 hide_index=True, width="stretch",
                                 column_config={"Link": st.column_config.LinkColumn("Link")})

        # delete
        with col_del:
            st.markdown("##### 🗑️ Delete useless mails")
            st.caption("Moves newsletters, ads, login codes and social-media notifications to the trash. "
                       "Starred mails are never touched.")
            user.keep_delete = st.text_area(
                "Keep these (one per line)", value=user.keep_delete, height=110, key="keep_delete",
                placeholder="invoice\nbank",
                help="A sender or subject containing one of these words is NOT deleted.")
            if scan is not None:
                doomed = cleanup.delete_candidates(scan, cleanup.parse_rules(user.keep_delete))
                st.write(f"**{len(doomed)}** of {len(scan)} scanned mails look useless.")
                if doomed:
                    st.dataframe([{"From": r["from"], "Subject": r["subject"], "Mailbox": r["login"]}
                                  for r in doomed[:200]], hide_index=True, width="stretch")
                    if len(doomed) > 200:
                        st.caption("Only the first 200 are shown, all of them will be moved.")
                    sure = st.checkbox(f"Yes, move these {len(doomed)} mails to the trash")
                    if st.button("Move to trash", disabled=not sure):
                        accounts = {a.id: a for a in user.accounts}
                        moved, errors = set(), []
                        with st.spinner("Moving..."):
                            for acc_id in {r["acc"] for r in doomed}:
                                acc, part = accounts.get(acc_id), [r for r in doomed if r["acc"] == acc_id]
                                try:
                                    m = imap_client.connect(acc.host, acc.port, acc.login,
                                                            crypto.decrypt(acc.password_enc))
                                    try:
                                        cleanup.move_to_trash(m, part)
                                    finally:
                                        m.logout()
                                    moved |= {(r["acc"], r["uid"]) for r in part}
                                except Exception as e:
                                    errors.append(f"{acc.login if acc else acc_id}: {e}")
                        st.session_state["scan"] = [r for r in scan if (r["acc"], r["uid"]) not in moved]
                        st.session_state["scan_errors"] = [f"Could not move mails of {e}" for e in errors]
                        if moved:
                            st.session_state["clean_msg"] = f"Moved {len(moved)} mails to the trash."
                        st.rerun()

    # ----------------------------------------------------------- preview
    with tab_prev:
        st.subheader("Try it out")
        st.write("Creates a summary right now from the same time window the next real run would use. "
                 "It does not use up that run.")
        setup_done = mailbox_ready(user) and notifier.is_configured(user)
        if not setup_done:
            st.warning("Finish steps 1 and 2 first.")
        also_send = st.checkbox("Also send it to me via my notification channel")
        if st.button("Create a summary now", type="primary", disabled=not setup_done):
            # save first
            s.commit()
            try:
                with st.spinner("Reading and summarising your mails... this can take a minute"):
                    text = pipeline.run_for_user(user)
                if text:
                    with st.container(border=True):
                        st.markdown(text.replace("\n", "  \n"))
                    if also_send:
                        notifier.send(user, text)
                        st.success("Sent")
                else:
                    st.info("Nothing important found in this period.")
            except Exception as e:
                st.error(f"Preview failed: {e}")

        # delete account
        st.divider()
        with st.expander("Delete my account and data"):
            st.write("This removes your account, saved settings and stored passwords/keys. "
                     "To also revoke access at the source, delete the app password in your mail provider.")
            if st.checkbox("Yes, delete everything"):
                if st.button("Delete my account now"):
                    s.delete(user)
                    s.commit()
                    st.session_state.clear()
                    st.rerun()

    # setup status (shown at the top)
    with status_box:
        show_status(user)

    # auto save
    s.commit()